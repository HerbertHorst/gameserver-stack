#!/usr/bin/env python3
"""Idle-Watcher: fragt laufende Spielserver ab (Steam-Query A2S, Minecraft-Statusabfrage oder offene
Verbindungen, z.B. bei BeamMP), stoppt sie ohne Spieler
und schreibt den Status für das Dashboard nach <GS_DASHBOARD_DIR>/entities/<name>.json.

Liest den von "gs apply" geprüften Stand aus generated/watcher.json, nie die rohe games.yml.
Zeigt außerdem den Zustand des WireGuard-Tunnels in der Karte VPS-Verbindung (entities/vps.json)."""
import contextlib
import json
import os
import re
import socket
import struct
import sys
import threading
import time
from datetime import datetime

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gscommon import clean_map_report, load_map_report, merge_map_report, read_env, safe_text, write_file  # noqa: E402
import vps  # noqa: E402

ROOT = os.path.normpath(os.environ["STACK_ROOT"])
CFG_PATH = os.path.join(ROOT, "generated", "watcher.json")
ENT_DIR = os.path.join(os.environ.get("GS_DASHBOARD_DIR") or os.path.join(ROOT, "generated", "dashboard"),
                       "entities")
REFRESH = 300  # Sekunden: so oft wird "Stand" auch ohne Änderung erneuert
VPS_INFO = os.path.join(ROOT, "generated", "vps", "command.json")
WG_CONF = os.path.join(ROOT, "wireguard", "wg0.conf")
POKE = os.path.join(ROOT, "generated", ".watcher-poke")
HANDSHAKE_MAX_AGE = 180  # WireGuard erneuert den Schlüssel alle 2 Minuten; danach gilt der Tunnel als weg
STATE_TEXT = {"missing": "Noch nie gestartet", "exited": "Gestoppt", "created": "Gestoppt",
              "restarting": "Startet neu", "paused": "Pausiert", "dead": "Fehler"}


def log(msg):
    print(f"[watcher {datetime.now():%H:%M:%S}] {msg}", flush=True)


class GameState:
    def __init__(self):
        self.idle_since = None     # Zeitpunkt der ersten Antwort mit 0 Spielern
        self.started_at = None     # erkennt Neustarts des Containers
        self.stopping = False
        self.last_written = None   # (Inhalt ohne Zeitstempel, Zeit)
        self.maps_seen = None      # zuletzt verarbeitete Map-Meldung des Servers (Rohtext)
        self.ram_high = False      # RAM-Warnung ist gerade an


def decide(state, now, running, started_at, answer, limit_s):
    """Reine Logik, testbar ohne Docker. answer: None (keine Antwort) oder Spielerzahl.
    Gibt (Text, soll_stoppen) zurück."""
    if not running:
        state.idle_since = None
        state.started_at = None
        return None, False
    if started_at != state.started_at:
        state.started_at = started_at
        state.idle_since = None
    if answer is None:
        if state.idle_since is None:
            return "Läuft, startet noch oder antwortet nicht", False
        text = "Läuft, antwortet gerade nicht"
    elif answer > 0:
        state.idle_since = None
        return "Läuft", False
    else:
        if state.idle_since is None:
            state.idle_since = now
        text = None
    rest = limit_s - (now - state.idle_since)
    if rest <= 0:
        return "Wird gestoppt (keine Spieler)", True
    return text or f"Läuft, leer (Stopp in ca. {int(rest / 60) + 1} min)", False


RAM_WARN, RAM_CLEAR = 85, 80   # Prozent der RAM-Grenze: Warnung an bzw. wieder aus
SWAP_WARN = 256 * 1024 ** 2    # kleine Mengen lagert der Kernel auch ohne Not aus
OOM_TEXT = "Abgestürzt: RAM-Grenze erreicht. Bitte RAM-Grenze erhöhen"


def ram_usage(stats, host_total):
    """(benutzt, Grenze) in Bytes aus den Docker-Statistiken oder None. Der Datei-Cache zählt nicht mit:
    den gibt der Kernel frei, bevor er einen Server beendet."""
    mem = (stats or {}).get("memory_stats") or {}
    used, limit = mem.get("usage"), mem.get("limit") or 0
    if not used:
        return None
    detail = mem.get("stats") or {}
    for key in ("active_file", "inactive_file"):
        used -= detail.get(f"total_{key}", detail.get(key, 0))   # total_*: cgroup v1
    if host_total and (not limit or limit > host_total):
        limit = host_total
    return (max(0, used), limit) if limit else None


def swap_used(cont):
    """Ausgelagerter Speicher eines Containers in Bytes (cgroup v2), 0 wenn unbekannt."""
    r = cont.exec_run(["cat", "/sys/fs/cgroup/memory.swap.current"], stdout=True, stderr=False)
    text = (r.output or b"")[:32].strip()
    return int(text) if r.exit_code == 0 and text.isdigit() else 0


def ram_status(state, usage, swap=0):
    """Texte für das Dashboard: (Auslastung, Warnung oder "")."""
    if usage is None:
        state.ram_high = False
        return "-", ""
    used, limit = usage
    pct = used * 100 / limit
    state.ram_high = pct >= (RAM_CLEAR if state.ram_high else RAM_WARN)
    text = f"{used / 1024 ** 3:.1f} von {round(limit / 1024 ** 3, 1):g} GB ({pct:.0f}\u00a0%)"
    warning = "⚠️ RAM fast voll. Bitte im Spiel speichern, dann neu starten oder die RAM-Grenze erhöhen."
    if swap >= SWAP_WARN:
        text += f", Swap {swap / 1024 ** 3:.1f} GB"
        return text, "⚠️ RAM reichte nicht, Swap wird benutzt: Es kann laggen. Bitte im Spiel speichern, dann neu starten oder die RAM-Grenze erhöhen."
    return text, warning if state.ram_high else ""


def host_memory(key):
    """Wert aus /proc/meminfo in Bytes (ein Container sieht den von Unraid), 0 wenn unbekannt."""
    with contextlib.suppress(OSError, ValueError, IndexError):
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith(key + ":"):
                    return int(line.split()[1]) * 1024
    return 0


MAP_FAILED_RE = re.compile(r"map load failed: ([A-Za-z0-9_.-]{1,64}) not found or invalid")


def log_problem(text):
    """Bekannte Startfehler aus dem Log eines Spielservers, als Text für das Dashboard, sonst None.
    Source-Spiele (Garry's Mod) laufen ohne Map weiter und beantworten dann keine Abfragen."""
    found = MAP_FAILED_RE.findall(text or "")
    if found:
        return f"Läuft ohne Map: {found[-1]} fehlt auf dem Server (aktive Workshop-Sammlung?)"
    return None


def read_container_file(cont, path, limit=2 * 1024 * 1024):
    """Inhalt einer normalen Datei aus einem Container (auch einem gestoppten) oder None."""
    import io
    import tarfile
    import docker
    try:
        stream, stat = cont.get_archive(path)
    except (docker.errors.NotFound, docker.errors.APIError):
        return None
    if int(stat.get("size") or 0) > limit:
        return None
    buf = bytearray()
    for chunk in stream:
        buf += chunk
        if len(buf) > limit + 65536:
            return None
    try:
        with tarfile.open(fileobj=io.BytesIO(bytes(buf))) as tar:
            member = next((m for m in tar.getmembers() if m.isfile()), None)   # keine Links
            return tar.extractfile(member).read(limit).decode("utf-8", "replace") if member else None
    except (tarfile.TarError, OSError):
        return None


def update_maps(name, text, state):
    """Map-Meldung des Servers prüfen und als stacks/<name>/maps.json ablegen. True, wenn sich etwas
    geändert hat (dann braucht das Dashboard neue Vorschläge)."""
    if text is None or text == state.maps_seen:
        return False
    state.maps_seen = text
    report = clean_map_report(text)
    if report is None or not report["all"]:
        return False
    path = os.path.join(ROOT, "stacks", name, "maps.json")
    old = load_map_report(path)
    new = merge_map_report(old, report)
    if new == old:
        return False
    write_file(path, json.dumps(new, ensure_ascii=False) + "\n", 0o644)
    return True


def refresh_dashboard():
    import subprocess
    gs = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gs.py")
    r = subprocess.run([sys.executable, gs, "generate"], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        log(f"Dashboard nicht neu erzeugt: {(r.stderr or r.stdout).strip()[-200:]}")


def load_cfg(last):
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        games = [g for g in cfg.get("games", []) if isinstance(g, dict) and g.get("name")]
        interval = min(max(int(cfg.get("interval_seconds", 30)), 10), 600)
        return {"games": games, "interval": interval}
    except FileNotFoundError:
        return last or {"games": [], "interval": 30}
    except Exception as e:
        log(f"watcher.json nicht lesbar ({e}), behalte den letzten Stand")
        return last or {"games": [], "interval": 30}


QUERY_TYPES = ("a2s", "minecraft", "tcpconn")
TCP_ESTABLISHED, TCP_LISTEN = "01", "0A"


def count_tcp_connections(proc_net_tcp, port):
    """Aufgebaute TCP-Verbindungen auf einem lokalen Port, aus /proc/net/tcp(6).
    Für Server ohne Statusabfrage: jeder verbundene Spieler hält eine Verbindung offen."""
    n, listening = 0, False
    for line in proc_net_tcp.splitlines()[:20000]:
        f = line.split()
        if len(f) < 4 or ":" not in f[1]:
            continue
        try:
            local_port = int(f[1].rsplit(":", 1)[1], 16)
        except ValueError:
            continue
        if local_port != port:
            continue
        if f[3] == TCP_ESTABLISHED:
            n += 1
        elif f[3] == TCP_LISTEN:
            listening = True
    return n if listening else None  # lauscht noch nicht: startet noch


def tcpconn_players(cont, port):
    r = cont.exec_run(["cat", "/proc/net/tcp", "/proc/net/tcp6"], stdout=True, stderr=False, demux=False)
    if r.exit_code not in (0, 1) or not r.output:  # 1: tcp6 fehlt, tcp reicht
        return None
    return count_tcp_connections(r.output[:4_000_000].decode("ascii", "replace"), port)
MC_MAX_RESPONSE = 256 * 1024


def mc_varint(n):
    n &= 0xFFFFFFFF
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def mc_read_varint(read):
    n = 0
    for i in range(5):
        b = read(1)[0]
        n |= (b & 0x7F) << (7 * i)
        if not b & 0x80:
            return n
    raise ValueError("VarInt zu lang")


def mc_status(host, port, timeout=3.0):
    """Minecraft Server List Ping: liefert das Status-JSON (Spielerzahl, Version, MOTD)."""
    with socket.create_connection((host, port), timeout=timeout) as s:
        s.settimeout(timeout)
        addr = host.encode()
        hs = b"\x00" + mc_varint(-1) + mc_varint(len(addr)) + addr + struct.pack(">H", port) + mc_varint(1)
        s.sendall(mc_varint(len(hs)) + hs + b"\x01\x00")
        buf = bytearray()

        def read(n):
            while len(buf) < n:
                chunk = s.recv(65536)
                if not chunk:
                    raise ConnectionError("Verbindung vorzeitig beendet")
                buf.extend(chunk)
            data = bytes(buf[:n])
            del buf[:n]
            return data

        length = mc_read_varint(read)
        if not 0 < length <= MC_MAX_RESPONSE:
            raise ValueError("unplausible Antwortlänge")
        body = read(length)
        pos = [0]

        def take(n):
            data = body[pos[0]:pos[0] + n]
            if len(data) < n:
                raise ValueError("Antwort abgeschnitten")
            pos[0] += n
            return data
        if mc_read_varint(take) != 0:
            raise ValueError("unerwartetes Paket")
        text_len = mc_read_varint(take)
        return json.loads(take(text_len).decode("utf-8"))


def query(game, cont=None):
    """(Spielerzahl, Map) oder (None, None), wenn der Server nicht antwortet."""
    q = game.get("query") or {}
    try:
        if q.get("type") == "tcpconn":
            return tcpconn_players(cont, int(q["port"])), None
        if q.get("type") == "minecraft":
            st = mc_status(game["ip"], int(q["port"]))
            return max(0, int(st["players"]["online"])), None
        import a2s
        info = a2s.info((game["ip"], int(q["port"])), timeout=3.0)
        players = max(0, int(info.player_count) - int(getattr(info, "bot_count", 0) or 0))
        return players, safe_text(getattr(info, "map_name", "") or "-")
    except Exception:
        return None, None


def map_from_env(env, map_key):
    """Erster gesetzter Wert, z.B. [MOD_MAP, MAP]: eine Mod-Karte hat Vorrang vor der Auswahl."""
    for k in (map_key if isinstance(map_key, list) else [map_key]):
        if env.get(k):
            return env[k]
    return "-"


def write_entity(name, data, state, now):
    key = json.dumps({k: v for k, v in data.items() if k != "Updated"}, sort_keys=True, ensure_ascii=False)
    if state.last_written and state.last_written[0] == key and now - state.last_written[1] < REFRESH:
        return
    try:
        write_file(os.path.join(ENT_DIR, f"{name}.json"), json.dumps(data, ensure_ascii=False) + "\n")
        state.last_written = (key, now)
    except OSError as e:
        log(f"{name}: Status konnte nicht geschrieben werden: {e}")


def stop_async(cont, name, state):
    def run():
        try:
            cont.stop(timeout=180)
            log(f"{name}: gestoppt")
        except Exception as e:
            log(f"{name}: Stop fehlgeschlagen: {e}")
        finally:
            state.stopping = False
    state.stopping = True
    threading.Thread(target=run, daemon=True).start()


def handle(client, game, state, now):
    import docker
    name = game["name"]
    env = read_env(os.path.join(ROOT, "stacks", name, ".env"))
    data = {"Name": name, "Title": safe_text(game.get("title", name), 60), "State": "missing", "Players": "-",
            "Map": safe_text(map_from_env(env, game.get("map_key") or "MAP")),
            "Ram": "-", "Warning": "",
            "Updated": datetime.now().strftime("%H:%M:%S")}
    cont = None
    try:
        cont = client.containers.get(name)
        if (cont.labels or {}).get("gs.game") != name:
            data["State"], data["StateText"] = "foreign", "Name von fremdem Container belegt"
            write_entity(name, data, state, now)
            return
        data["State"] = cont.status
    except docker.errors.NotFound:
        pass
    running = data["State"] == "running"
    if state.stopping:
        data["StateText"] = "Wird gestoppt"
        write_entity(name, data, state, now)
        return
    usage, swap = None, 0
    if running:
        # one_shot: Docker antwortet sofort, statt für die CPU-Werte eine Sekunde zu messen
        with contextlib.suppress(Exception):
            usage = ram_usage(client.api.stats(cont.id, stream=False, one_shot=True), host_memory("MemTotal"))
        if host_memory("SwapTotal"):
            with contextlib.suppress(Exception):
                swap = swap_used(cont)
    data["Ram"], data["Warning"] = ram_status(state, usage, swap)
    has_query = (game.get("query") or {}).get("type") in QUERY_TYPES
    if running and not has_query:
        state.idle_since = None
        data["StateText"] = "Läuft (kein Auto-Stopp, bitte selbst stoppen)"
    elif running:
        players, map_name = query(game, cont)
        if players is not None:
            data["Players"] = players
            if map_name and map_name != "-":
                data["Map"] = map_name
        limit = int(game.get("idle_minutes", 15)) * 60
        text, stop = decide(state, now, True, cont.attrs["State"].get("StartedAt"), players, limit)
        if game.get("maps_report") and update_maps(name, read_container_file(cont, game["maps_report"]), state):
            log(f"{name}: Der Server hat seine Maps gemeldet, das Dashboard übernimmt sie")
            refresh_dashboard()
        if players is None:
            # Keine Antwort: steht der Grund im Log des Servers?
            with contextlib.suppress(Exception):
                text = log_problem(cont.logs(tail=300).decode(errors="replace")) or text
        data["StateText"] = text
        if stop:
            log(f"{name}: {limit // 60} min ohne Spieler, stoppe Container")
            stop_async(cont, name, state)
    else:
        decide(state, now, False, None, None, 0)
        data["StateText"] = STATE_TEXT.get(data["State"], safe_text(data["State"]).capitalize())
        if data["State"] == "exited" and cont.attrs["State"].get("OOMKilled"):
            data["StateText"] = OOM_TEXT
    write_entity(name, data, state, now)


def handshake_text(stamp, now):
    """Text und verbunden ja/nein aus dem Zeitpunkt des letzten WireGuard-Handshakes (0 = nie)."""
    if not stamp:
        return "noch keine Verbindung zum VPS", False
    if now - stamp < HANDSHAKE_MAX_AGE:
        return "verbunden", True
    return f"unterbrochen seit {datetime.fromtimestamp(stamp):%d.%m. %H:%M}", False


def tunnel_status(client, now):
    import docker
    try:
        c = client.containers.get("gs-gateway")
    except docker.errors.NotFound:
        return "Gateway läuft nicht", False
    if c.status != "running":
        return "Gateway läuft nicht", False
    r = c.exec_run(["wg", "show", "wg0", "latest-handshakes"])
    if r.exit_code != 0:
        return "WireGuard im Gateway nicht aktiv", False
    parts = (r.output or b"").decode(errors="replace").split()
    stamp = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    return handshake_text(stamp, now)


class VpsState:
    last = None


def handle_vps(client, st, now):
    info = None
    with contextlib.suppress(OSError, ValueError):
        with open(VPS_INFO, encoding="utf-8") as f:
            info = json.load(f)
    if not isinstance(info, dict):
        info = None
    manual = info is None and os.path.exists(WG_CONF)
    text, ok = tunnel_status(client, now) if info or manual else ("", False)
    fields = vps.status_fields(info, text, ok, manual=manual)
    if fields != st.last:
        write_file(os.path.join(ENT_DIR, "vps.json"), json.dumps(fields, ensure_ascii=False) + "\n", 0o600)
        st.last = fields


SESSION_LIMIT = 30 * 86400   # wie SESSION_DAYS in gs.py
RESTART_FLAG = os.path.join(os.path.dirname(ENT_DIR), ".gs-restart")
SESSIONS = os.path.join(os.path.dirname(ENT_DIR), "sessions.yaml")


def sessions_need_trim(now):
    """True, wenn in sessions.yaml Anmeldungen mit der Jahresfrist von OliveTin stehen."""
    try:
        with open(SESSIONS, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        return any(isinstance(v, dict) and isinstance(v.get("expiry"), int) and v["expiry"] > now + SESSION_LIMIT + 86400
                   for prov in (data.get("providers") or {}).values()
                   for v in ((prov or {}).get("sessions") or {}).values())
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        return False


def nightly_session_trim(st, now):
    """Einmal pro Nacht (4 Uhr): OliveTin neu starten lassen, damit der Entrypoint neue Anmeldungen auf
    30 Tage kürzt. OliveTin liest sessions.yaml nur beim Start. Ohne neue Anmeldungen passiert nichts."""
    t = time.localtime(now)
    day = time.strftime("%Y-%m-%d", t)
    if t.tm_hour != 4 or st.get("day") == day:
        return
    st["day"] = day
    if sessions_need_trim(now) and not os.path.exists(RESTART_FLAG):
        log("Dashboard startet kurz neu: Anmeldungen werden auf 30 Tage begrenzt")
        write_file(RESTART_FLAG, json.dumps({"revoke": []}) + "\n", 0o600)


def wait(seconds):
    """Schlafen, aber sofort weitermachen, wenn gs.py den Watcher anstößt (z.B. nach VPS verbinden)."""
    end = time.time() + seconds
    while time.time() < end:
        if os.path.exists(POKE):
            with contextlib.suppress(OSError):
                os.unlink(POKE)
            return
        time.sleep(1)


def main():
    import docker
    client = docker.from_env(version="auto")
    states, cfg, mtime, vps_state, night = {}, None, None, VpsState(), {}
    log("gestartet")
    while True:
        try:
            m = os.path.getmtime(CFG_PATH)
        except OSError:
            m = None
        if m != mtime or cfg is None:
            cfg, mtime = load_cfg(cfg), m
            log(f"{len(cfg['games'])} Spiel(e) werden überwacht")
        now = time.time()
        for game in cfg["games"]:
            try:
                handle(client, game, states.setdefault(game["name"], GameState()), now)
            except Exception as e:
                log(f"{game.get('name')}: Fehler bei der Abfrage: {e}")
        try:
            handle_vps(client, vps_state, now)
        except Exception as e:
            log(f"VPS-Verbindung: Fehler bei der Abfrage: {e}")
        try:
            nightly_session_trim(night, now)
        except Exception as e:
            log(f"Anmeldungen begrenzen: {e}")
        wait(cfg["interval"])


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""gameserver-stack: Generator, Bootstrap und Verwaltung.

Läuft im Steuer-Container. Der Projektordner (STACK_ROOT) ist dort unter demselben
Pfad eingebunden wie auf dem Host, damit docker compose Host-Pfade weiterreichen kann.

Befehle (meist über das Skript "gs" aufgerufen):
  bootstrap                  beim Containerstart: Migration, Netz, Generieren, Gateway
  sync                       Generieren und Gateway abgleichen (gs apply)
  generate                   nur Dateien erzeugen
  add-game <name> <vorlage>  Spiel aus einer Vorlage anlegen (--ram <GB>: RAM-Grenze, Standard 16)
  remove-game <name>         Spiel entfernen (Spieldaten bleiben)
  set-ram <name> <GB>        RAM-Grenze ändern, 0 = keine Grenze (game.sh ram startet laufende Server neu)
  list | templates           Spiele bzw. Vorlagen auflisten
  vps-setup                  VPS-Verbindung einrichten (Schlüssel, wg0.conf, Befehl für den VPS)
  vps-command | vps-check    Befehl für den VPS ausgeben bzw. Verbindung prüfen
  vps-rules                  nur das Weiterleitungs-Skript für den VPS ausgeben
  hash                       Passwort von stdin als Argon2-Hash ausgeben
  set-user | del-user | list-users | self-passwd
  disconnect-self | purge-sessions   intern, vom Entrypoint benutzt
"""
import argparse
import contextlib
import copy
import fcntl
import hashlib
import html
import ipaddress
import itertools
import json
import os
import re
import secrets
import shutil
import socket
import stat
import string
import subprocess
import sys
import time

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gscommon import MAP_FILE_RE, load_map_report, parse_env_lines, read_env, write_file  # noqa: E402
import vps  # noqa: E402

ROOT = os.path.normpath(os.environ["STACK_ROOT"]) if os.environ.get("STACK_ROOT") else ""
GS_HOME = os.environ.get("GS_HOME", "/opt/gs")
GEN = os.path.join(ROOT, "generated")
DASH_DIR = os.path.normpath(os.environ.get("GS_DASHBOARD_DIR") or os.path.join(GEN, "dashboard"))
DATA_ROOT = (os.environ.get("GAMEDATA_ROOT") or "/mnt/user/appdata").rstrip("/")
GAMES_YML = os.path.join(ROOT, "games.yml")
USERS_YML = os.path.join(ROOT, "users.yml")
WG_DIR = os.path.join(ROOT, "wireguard")
STACKS = os.path.join(ROOT, "stacks")
REMOVED = os.path.join(STACKS, ".entfernt")
VPS_KEY = os.path.join(WG_DIR, "vps.key")             # privater Schlüssel des VPS, für den Befehl
VPS_INFO = os.path.join(GEN, "vps", "command.json")   # Befehl für den VPS, liest der Watcher
VPS_ENTITY = os.path.join(DASH_DIR, "entities", "vps.json")
WATCHER_POKE = os.path.join(GEN, ".watcher-poke")     # weckt den Watcher sofort auf
ADMIN_STAMP = os.path.join(GEN, ".template-admin")   # Stand von GS_ADMIN_USER/GS_ADMIN_PASSWORD
CORE_COMPOSE = os.path.join(GS_HOME, "core", "docker-compose.yml")
PROJECT = "gameserver-stack"
NETWORK = "gs_games"
CONFIG_MARK = "# gameserver-stack: generiert aus games.yml und users.yml, nicht von Hand ändern"
THEME = "gameserver-stack"
# OliveTin legt Kacheln in ein Raster aus gleich hohen 180-px-Spalten. Die Karte VPS-Verbindung braucht für den
# Befehl eine ganze Zeile und nutzt deshalb Flexbox: Status über die volle Breite, Buttons mittig darunter.
# Das Theme steckt in einer CSS-Ebene, deshalb !important.
THEME_CSS = """/* gameserver-stack, generiert */
fieldset.gs-wide { display: flex !important; flex-wrap: wrap !important; justify-content: center !important; }
fieldset.gs-wide > * { flex: 0 0 180px !important; }
fieldset.gs-wide > .display.gs-wide { flex: 1 1 100% !important; text-align: left !important; }
.choice-combobox-list li.gs-aus { opacity: .45 !important; cursor: not-allowed !important; background: none !important; }
"""
# OliveTin kennt keine gesperrten Einträge in Auswahllisten. Dieses Skript graut im Map-Feld die Maps
# ausgeschalteter Sammlungen aus (erkennbar an MAP_OFF_MARK) und nimmt sie von Klick und Enter aus.
# Ohne das Skript bliebe es bei normalen Einträgen, das Speichern lehnt gs.py in jedem Fall ab.
MAP_OFF_MARK = " · Sammlung aus: "
CUSTOM_JS = """// gameserver-stack, generiert
(function () {
  var liste = '#arg-listbox-s_map', marke = '""" + MAP_OFF_MARK + """';
  function aus(li) { return !!li && li.textContent.indexOf(marke) >= 0; }
  function markieren() {
    document.querySelectorAll(liste + ' li').forEach(function (li) {
      var a = aus(li);
      if (li.classList.contains('gs-aus') !== a) li.classList.toggle('gs-aus', a);
      if ((li.getAttribute('aria-disabled') === 'true') !== a) li.setAttribute('aria-disabled', String(a));
    });
  }
  new MutationObserver(markieren).observe(document.documentElement,
    { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['class'] });
  document.addEventListener('mousedown', function (e) {
    var li = e.target.closest && e.target.closest(liste + ' li');
    if (aus(li)) { e.preventDefault(); e.stopPropagation(); }
  }, true);
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && e.target.id === 'arg-field-s_map' && aus(document.querySelector(liste + ' li.highlighted'))) {
      e.preventDefault(); e.stopPropagation();
    }
  }, true);
})();
"""
RESTART_FLAG = os.path.join(DASH_DIR, ".gs-restart")

GAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,30}")
USER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")
KEY_RE = re.compile(r"[A-Z][A-Z0-9_]{0,40}")
VALUE_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
TITLE_RE = re.compile(r"[^\x00-\x1f\x7f<>&\"`$\\]{1,60}")
IFACE_RE = re.compile(r"[A-Za-z0-9_.@-]{1,15}")
PORT_RE = re.compile(r"(\d{1,5})(?:-(\d{1,5}))?/(udp|tcp)")
RESERVED_NAMES = {"gateway", "gs-gateway", "gameserver-stack", NETWORK}
RESERVED_KEYS = {"STACK_NAME", "GAME_IP", "STEAMCMD_DIR", "SERVERFILES_DIR", "MEM_LIMIT", "EULA", "WHITELIST", "OPS"}
# Auf dem VPS belegt: SSH und Caddy. 1337/tcp ist das Dashboard, das nur über Caddy erreichbar sein soll.
RESERVED_PORTS = {("tcp", 22): "SSH auf dem VPS", ("tcp", 80): "Caddy auf dem VPS",
                  ("tcp", 443): "Caddy auf dem VPS", ("udp", 443): "Caddy auf dem VPS (HTTP/3)",
                  ("tcp", 1337): "das Dashboard"}
# Bereiche, die der VPS einmalig in den Tunnel weiterleitet. Welcher Port bei welchem Spiel landet,
# entscheidet das Gateway auf Unraid, deshalb muss für neue Spiele auf dem VPS nichts geändert werden.
DEFAULT_PUBLIC_PORTS = ["7777-7799/udp", "8766-8775/udp", "25565-25574/tcp", "27015-27050/udp",
                        "30814-30823/tcp", "30814-30823/udp"]
HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
# Eingabemuster für Text-Einstellungen: nur eine Zeichenklasse mit Längenangabe, z.B. [A-Za-z0-9_-]{8,32}
PATTERN_RE = re.compile(r"\[((?:A-Z|a-z|0-9|[_.: ]|\\?-)+)\]\{(\d{1,2}),(\d{1,2})\}")
PLACEHOLDER_RE = re.compile(r"\{([A-Z][A-Z0-9_]{0,40})(?:\+(\d{1,3}))?\}")
ROLES = ("spieler", "leitung")
SETTING_TYPES = ("choice", "text", "secret", "bool")
ACCESS_ROLES = {"spieler": "Spielt mit", "leitung": "Spielleitung", "aus": "Sieht das Spiel nicht"}
# RAM-Grenze (MEM_LIMIT in stacks/<name>/.env) in ganzen GB, 0 = keine Grenze. Nur Admins setzen sie.
RAM_RE = re.compile(r"[0-9]{1,4}")
RAM_DEFAULT_GB = 16
RAM_MAX_GB = 1024
TEMPLATE_GAME_KEYS = ("map_key", "idle_minutes", "whitelist", "workshop", "settings", "info", "accept", "require")
# Garry's Mod: Workshop-Sammlungen (nur Admins) und Konsolenvariablen aus den Einstellungen
CONVAR_RE = re.compile(r"[a-z][a-z0-9_]{0,40}")
GAMEMODE_RE = re.compile(r"[a-z0-9_]{1,32}")
WORKSHOP_ID_RE = re.compile(r"[0-9]{1,20}")
WORKSHOP_LINK_RE = r"[A-Za-z0-9:/?=&._%-]{1,300}"
WORKSHOP_MAX = 50          # Sammlungen pro Server
WORKSHOP_MAX_ITEMS = 3000  # Addons pro Server, über alle aktiven Sammlungen
STEAM_API = "https://api.steampowered.com/ISteamRemoteStorage"
GMOD_APP_ID = 4000
MIN_PASSWORD = 10
QUERY_TYPES = ("a2s", "minecraft", "tcpconn", "none")
MC_NAME_RE = re.compile(r"[A-Za-z0-9_]{3,16}")
GROUPS = ("players", "admins")


def log(msg):
    print(f"[gs] {msg}", flush=True)


def die(msg):
    print(f"Fehler: {msg}", file=sys.stderr, flush=True)
    sys.exit(1)


def need_root():
    if not ROOT or not os.path.isdir(ROOT):
        die(f"STACK_ROOT '{ROOT}' ist nicht eingebunden")


@contextlib.contextmanager
def lock():
    """Verhindert, dass zwei gs-Aufrufe (Konsole, Dashboard, Bootstrap) gleichzeitig Dateien schreiben."""
    os.makedirs(GEN, exist_ok=True)
    with open(os.path.join(GEN, ".lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def load_yaml(path, default=None):
    if not os.path.exists(path):
        if default is not None:
            return default
        die(f"{path} fehlt")
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as e:
        die(f"{os.path.basename(path)} ist kein gültiges YAML:\n{e}")
    if data is None:
        return {}
    if not isinstance(data, dict):
        die(f"{os.path.basename(path)}: oberste Ebene muss aus Schlüsseln bestehen")
    return data


def template_dirs():
    return [os.path.join(ROOT, "custom-templates"), os.path.join(GS_HOME, "templates")]


def find_template(name):
    if not GAME_RE.fullmatch(name or ""):
        return None
    for d in template_dirs():
        p = os.path.join(d, name)
        if os.path.isfile(os.path.join(p, "game.yml")):
            return p
    return None


def parse_port(spec, where):
    m = PORT_RE.fullmatch(str(spec))
    if not m:
        die(f"{where}: ungültige Port-Angabe '{spec}' (Beispiel: 7777-7778/udp)")
    lo = int(m.group(1))
    hi = int(m.group(2)) if m.group(2) else lo
    if not (1 <= lo <= hi <= 65535):
        die(f"{where}: Port-Bereich '{spec}' ist ungültig")
    return lo, hi, m.group(3)


def first_host(subnet):
    return next(iter(subnet.hosts()))


# ------------------------------------------------------------------ games.yml lesen und prüfen
def section(cfg, key):
    v = cfg.get(key)
    if v is None:
        v = {}
    if not isinstance(v, dict):
        die(f"games.yml: '{key}' muss ein Abschnitt mit Schlüsseln sein")
    cfg[key] = v
    return v


def load_cfg():
    cfg = load_yaml(GAMES_YML)
    gw = section(cfg, "gateway")
    gw.setdefault("tunnel_ip", "10.10.10.2")
    gw.setdefault("vps_tunnel_ip", "10.10.10.1")
    gw.setdefault("vps_public_if", "auto")
    gw.setdefault("ip", "172.30.0.2")
    gw.setdefault("public_ports", list(DEFAULT_PUBLIC_PORTS))
    gw.setdefault("public_host", "")
    gw.setdefault("dashboard_domain", "")
    net = section(cfg, "network")
    net.setdefault("subnet", "172.30.0.0/24")
    dash = section(cfg, "dashboard")
    dash.setdefault("ip", "172.30.0.3")
    dash.setdefault("title", "Gameserver")
    w = section(cfg, "watcher")
    w.setdefault("interval_seconds", 30)
    w.setdefault("default_idle_minutes", 15)
    games = cfg.get("games")
    if games is None:
        games = []
    if not isinstance(games, list) or not all(isinstance(g, dict) for g in games):
        die("games.yml: 'games' muss eine Liste von Einträgen sein")
    cfg["games"] = games
    return cfg


def net_params(cfg=None):
    """Subnetz und feste IPs, auch wenn der Rest von games.yml fehlerhaft ist."""
    defaults = ("172.30.0.0/24", "172.30.0.2", "172.30.0.3")
    try:
        if cfg is None:
            with open(GAMES_YML, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
        subnet = str(ipaddress.ip_network(str((cfg.get("network") or {}).get("subnet", defaults[0]))))
        gw = str(ipaddress.ip_address(str((cfg.get("gateway") or {}).get("ip", defaults[1]))))
        dash = str(ipaddress.ip_address(str((cfg.get("dashboard") or {}).get("ip", defaults[2]))))
        return subnet, gw, dash
    except Exception:
        return defaults


def as_ip(value, where):
    try:
        return ipaddress.ip_address(str(value))
    except ValueError:
        die(f"{where}: '{value}' ist keine gültige IP-Adresse")


def as_int(value, where, lo, hi):
    if isinstance(value, bool) or not isinstance(value, int) or not (lo <= value <= hi):
        die(f"{where}: muss eine Zahl zwischen {lo} und {hi} sein (ist '{value}')")
    return value


def check_title(value, where):
    if not isinstance(value, str) or not TITLE_RE.fullmatch(value) or value != value.strip():
        die(f"{where}: Titel '{value}' ist ungültig (1-60 Zeichen, keine Zeilenumbrüche, keine Zeichen wie < > & \" $ `)")
    return value


def wg_endpoint_port():
    """UDP-Port des WireGuard-Servers auf dem VPS, darf kein Spiel benutzen."""
    try:
        with open(os.path.join(WG_DIR, "wg0.conf"), encoding="utf-8") as f:
            for line in f:
                m = re.match(r"\s*Endpoint\s*=\s*\S+:(\d+)\s*$", line)
                if m:
                    return int(m.group(1))
    except OSError:
        pass
    return None


def reserved_ports():
    reserved = dict(RESERVED_PORTS)
    wgp = wg_endpoint_port()
    if wgp:
        reserved[("udp", wgp)] = "WireGuard auf dem VPS"
    return reserved


def public_ranges(gw, reserved):
    pp = gw.get("public_ports")
    if not isinstance(pp, list) or not pp:
        die("gateway.public_ports muss eine Liste von Port-Bereichen sein, z.B. 25565-25574/tcp")
    ranges = []
    for spec in pp:
        lo, hi, proto = parse_port(spec, "gateway.public_ports")
        if hi - lo > 1000:
            die(f"gateway.public_ports: {spec} ist zu groß (höchstens 1000 Ports pro Bereich)")
        for (rproto, rport), what in reserved.items():
            if rproto == proto and lo <= rport <= hi:
                die(f"gateway.public_ports: {spec} enthält Port {rport}/{proto} ({what})")
        for p2, lo2, hi2 in ranges:
            if p2 == proto and lo <= hi2 and lo2 <= hi:
                die(f"gateway.public_ports: {spec} überschneidet sich mit einem anderen Bereich")
        ranges.append((proto, lo, hi))
    return ranges


def in_ranges(ranges, lo, hi, proto):
    return any(p == proto and rlo <= lo and hi <= rhi for p, rlo, rhi in ranges)


def choice_values(s):
    """[(Wert, Anzeigetext)] einer Auswahl-Einstellung."""
    out = []
    for c in s.get("choices") or []:
        if isinstance(c, dict):
            out.append((str(c["value"]), str(c.get("title") or c["value"])))
        else:
            out.append((str(c), str(c)))
    return out


def bool_values(s):
    """(Wert für an, Wert für aus) einer Ja/Nein-Einstellung."""
    v = s.get("values") or ["true", "false"]
    return str(v[0]), str(v[1])


def pattern_hint(pattern):
    m = PATTERN_RE.fullmatch(pattern)
    chars = m.group(1).replace("A-Z", "").replace("a-z", "").replace("0-9", "").replace("\\-", "-")
    extra = ", ".join("Leerzeichen" if c == " " else c for c in chars) if chars else ""
    lo, hi = int(m.group(2)), int(m.group(3))
    length = (f"bis {hi} Zeichen, leer erlaubt" if lo == 0 else
              f"genau {hi} Zeichen" if lo == hi else f"{lo} bis {hi} Zeichen")
    return f"Buchstaben, Ziffern{(', ' + extra) if extra else ''}; {length}"


def safe_long_text(v, limit=400):
    """Erklärtexte (Dashboard-Hinweise): wie Titel, nur länger."""
    return isinstance(v, str) and 0 < len(v) <= limit and not re.search(r"[\x00-\x1f\x7f<>&\"`$\\]", v)


def validate(cfg):
    gw, dash, w = cfg["gateway"], cfg["dashboard"], cfg["watcher"]
    try:
        subnet = ipaddress.ip_network(str(cfg["network"]["subnet"]))
    except ValueError:
        die(f"network.subnet '{cfg['network']['subnet']}' ist kein gültiges Netz")
    if cfg["network"].get("name", NETWORK) != NETWORK:
        log(f"Hinweis: network.name wird nicht mehr unterstützt, das Netz heißt immer {NETWORK}")
    bridge = first_host(subnet)
    as_ip(gw["tunnel_ip"], "gateway.tunnel_ip")
    as_ip(gw["vps_tunnel_ip"], "gateway.vps_tunnel_ip")
    pif = str(gw["vps_public_if"])
    if pif != "auto" and not IFACE_RE.fullmatch(pif):
        die(f"gateway.vps_public_if '{pif}' ist kein gültiger Interface-Name")
    check_title(dash["title"], "dashboard.title")
    as_int(w["interval_seconds"], "watcher.interval_seconds", 10, 600)
    as_int(w["default_idle_minutes"], "watcher.default_idle_minutes", 1, 1440)

    used_ips = {}
    for key, val in (("gateway.ip", gw["ip"]), ("dashboard.ip", dash["ip"])):
        ip = as_ip(val, key)
        if ip not in subnet or ip == bridge or ip == subnet.broadcast_address:
            die(f"{key} {ip} liegt nicht nutzbar in {subnet}")
        if ip in used_ips:
            die(f"{key} {ip} ist doppelt vergeben")
        used_ips[ip] = key

    reserved = reserved_ports()
    ranges = public_ranges(gw, reserved)
    host = gw.get("public_host") or ""
    if not isinstance(host, str) or (host and not HOST_RE.fullmatch(host)):
        die(f"gateway.public_host '{host}' ist keine gültige Adresse (IP oder Domain)")
    dd = gw.get("dashboard_domain") or ""
    if not isinstance(dd, str) or (dd and not vps.DOMAIN_RE.fullmatch(dd)):
        die(f"gateway.dashboard_domain '{dd}' ist kein gültiger Domainname")
    names, entities, titles, public_ports = set(), set(), set(), {}
    for g in cfg["games"]:
        name = g.get("name")
        where = f"Spiel '{name}'"
        for key in ("name", "title", "ip", "ports"):
            if key not in g:
                die(f"{where}: '{key}' fehlt")
        if not isinstance(name, str) or not GAME_RE.fullmatch(name) or name in RESERVED_NAMES:
            die(f"Ungültiger Spielname '{name}' (a-z, 0-9, - und _, höchstens 31 Zeichen)")
        if name in names:
            die(f"Spielname doppelt: {name}")
        names.add(name)
        ent = "g_" + name.replace("-", "_")
        if ent in entities:
            die(f"{where}: Name kollidiert mit einem anderen Spiel (- und _ gelten als gleich)")
        entities.add(ent)
        title = check_title(g["title"], f"{where}, title")
        if title.lower() in titles:
            die(f"{where}: Titel '{title}' wird schon von einem anderen Spiel benutzt")
        titles.add(title.lower())
        ip = as_ip(g["ip"], f"{where}, ip")
        if ip not in subnet or ip == bridge or ip == subnet.broadcast_address:
            die(f"{where}: IP {ip} liegt nicht nutzbar in {subnet}")
        if ip in used_ips:
            die(f"{where}: IP {ip} ist schon von {used_ips[ip]} belegt")
        used_ips[ip] = where
        if not isinstance(g["ports"], list) or not g["ports"]:
            die(f"{where}: 'ports' muss eine Liste mit mindestens einem Port sein")
        for p in g["ports"]:
            lo, hi, proto = parse_port(p, where)
            if not in_ranges(ranges, lo, hi, proto):
                die(f"{where}: Port {p} liegt außerhalb von gateway.public_ports. Den Bereich in games.yml erweitern "
                    f"und das VPS-Skript neu einspielen (gs vps-rules).")
            for port in range(lo, hi + 1):
                if (proto, port) in reserved:
                    die(f"{where}: Port {port}/{proto} ist reserviert für {reserved[(proto, port)]}")
                if (proto, port) in public_ports:
                    die(f"Port {port}/{proto} wird von '{public_ports[(proto, port)]}' und '{name}' benutzt. "
                        f"Am VPS gibt es nur eine IP, jedes Spiel braucht eigene Ports.")
                public_ports[(proto, port)] = name
        q = g.get("query") or {"type": "none"}
        if not isinstance(q, dict) or q.get("type") not in QUERY_TYPES:
            die(f"{where}: query.type muss {', '.join(QUERY_TYPES)} sein")
        if q["type"] != "none":
            as_int(q.get("port"), f"{where}, query.port", 1, 65535)
        mk = g.get("map_key", "MAP")
        mk = mk if isinstance(mk, list) else [mk]
        if not mk or not all(isinstance(k, str) and KEY_RE.fullmatch(k) for k in mk):
            die(f"{where}: map_key muss ein Variablenname in Großbuchstaben (oder eine Liste davon) sein, z.B. LEVEL")
        if g.get("whitelist") not in (None, "minecraft"):
            die(f"{where}: whitelist kennt nur den Wert minecraft")
        if g.get("workshop") not in (None, "garrysmod"):
            die(f"{where}: workshop kennt nur den Wert garrysmod")
        for key in ("leaders", "hidden_for"):
            v = g.get(key) or []
            if not isinstance(v, list) or not all(isinstance(u, str) and USER_RE.fullmatch(u) for u in v):
                die(f"{where}: '{key}' muss eine Liste von Benutzernamen sein")
        acc = g.get("accept")
        if acc is not None:
            if not isinstance(acc, dict) or not isinstance(acc.get("key"), str) or not KEY_RE.fullmatch(acc["key"]):
                die(f"{where}: accept braucht 'key', z.B. EULA")
            check_title(acc.get("title"), f"{where}, accept.title")
            if "url" in acc and not (isinstance(acc["url"], str) and re.fullmatch(r"https://[A-Za-z0-9./_-]{1,200}", acc["url"])):
                die(f"{where}: accept.url muss eine https-Adresse sein")
        req = g.get("require") or []
        if not isinstance(req, list):
            die(f"{where}: 'require' muss eine Liste sein")
        for r in req:
            if not isinstance(r, dict) or not isinstance(r.get("key"), str) or not KEY_RE.fullmatch(r["key"]):
                die(f"{where}: require-Einträge brauchen 'key', z.B. AUTH_KEY")
            check_title(r.get("title"), f"{where}, require.title")
            if "hint" in r and not safe_long_text(r["hint"]):
                die(f"{where}: require.hint ist zu lang oder enthält unerlaubte Zeichen")
        info = g.get("info") or []
        if not isinstance(info, list):
            die(f"{where}: 'info' muss eine Liste sein")
        for it in info:
            if not isinstance(it, dict) or ("key" in it) == ("value" in it):
                die(f"{where}: info-Einträge brauchen 'title' und entweder 'key' oder 'value'")
            check_title(it.get("title"), f"{where}, info")
            if "key" in it and not (isinstance(it["key"], str) and KEY_RE.fullmatch(it["key"])):
                die(f"{where}: info.key '{it['key']}' ist kein Variablenname")
            if "value" in it:
                check_title(it["value"], f"{where}, info.value")
            if it.get("role", "spieler") not in ROLES:
                die(f"{where}: info.role muss spieler oder leitung sein")
        if "idle_minutes" in g:
            as_int(g["idle_minutes"], f"{where}, idle_minutes", 1, 1440)
        settings = g.get("settings") or []
        if not isinstance(settings, list):
            die(f"{where}: 'settings' muss eine Liste sein")
        keys = set()
        for s in settings:
            if not isinstance(s, dict) or not isinstance(s.get("key"), str) or not KEY_RE.fullmatch(s["key"]):
                die(f"{where}: Einstellung braucht 'key' in Großbuchstaben, z.B. MAP")
            if s["key"] in RESERVED_KEYS or s["key"].endswith(("_DIR", "_PORT")):
                die(f"{where}: {s['key']} darf nicht über das Dashboard änderbar sein")
            if s["key"] in keys:
                die(f"{where}: Einstellung {s['key']} doppelt")
            keys.add(s["key"])
            check_title(s.get("title"), f"{where}, Einstellung {s['key']}")
            if s.get("role", "spieler") not in ROLES:
                die(f"{where}: Einstellung {s['key']}: role muss spieler oder leitung sein")
            stype = s.get("type", "choice")
            if stype not in SETTING_TYPES:
                die(f"{where}: Einstellung {s['key']}: type muss choice, text, secret oder bool sein")
            if "description" in s and not safe_long_text(s["description"]):
                die(f"{where}: Einstellung {s['key']}: description ist zu lang oder enthält unerlaubte Zeichen")
            if stype == "bool":
                vals = s.get("values", ["true", "false"])
                if not isinstance(vals, list) or len(vals) != 2 or vals[0] == vals[1] or \
                        not all(VALUE_RE.fullmatch(str(v)) for v in vals):
                    die(f"{where}: Einstellung {s['key']}: values braucht zwei Werte für an und aus, z.B. [True, False]")
            elif stype == "choice":
                choices = s.get("choices")
                if not isinstance(choices, list) or not choices:
                    die(f"{where}: Einstellung {s['key']} braucht eine Liste 'choices'")
                for c in choices:
                    v = c.get("value") if isinstance(c, dict) else c
                    if not VALUE_RE.fullmatch(str(v)):
                        die(f"{where}: Auswahl '{v}' bei {s['key']} enthält unerlaubte Zeichen (A-Z, 0-9, _ . : -)")
                    if isinstance(c, dict) and "title" in c:
                        check_title(c["title"], f"{where}, Auswahl bei {s['key']}")
            else:
                m = PATTERN_RE.fullmatch(str(s.get("pattern", "")))
                if not m or int(m.group(2)) > int(m.group(3)) or int(m.group(3)) > 64:
                    die(f"{where}: Einstellung {s['key']} braucht 'pattern' wie [A-Za-z0-9_-]{{8,32}}")
            if "suggestions" in s:
                sug = s["suggestions"]
                if stype != "text" or not isinstance(sug, list) or len(sug) > 100:
                    die(f"{where}: Einstellung {s['key']}: suggestions gibt es nur bei type text, als Liste")
                for c in sug:
                    v = c.get("value") if isinstance(c, dict) else c
                    if not VALUE_RE.fullmatch(str(v)) or not re.fullmatch(s["pattern"], str(v)):
                        die(f"{where}: Vorschlag '{v}' bei {s['key']} passt nicht zum Muster")
                    if isinstance(c, dict) and "title" in c:
                        check_title(c["title"], f"{where}, Vorschlag bei {s['key']}")
            if "version_of" in s and (s["version_of"] != "minecraft" or stype != "text"):
                die(f"{where}: Einstellung {s['key']}: version_of kennt nur minecraft, bei type text")
            if "convar" in s or "gamemode" in s:
                # Wird als Lua-Datei auf den Server geschrieben, daher nur feste Werte aus der Vorlage
                if g.get("workshop") != "garrysmod" or stype not in ("choice", "bool"):
                    die(f"{where}: Einstellung {s['key']}: convar gibt es nur bei Garry's Mod und type choice oder bool")
                if not (isinstance(s.get("convar"), str) and CONVAR_RE.fullmatch(s["convar"])):
                    die(f"{where}: Einstellung {s['key']}: convar muss ein Konsolenbefehl wie ttt_traitor_pct sein")
                if "gamemode" in s and not (isinstance(s["gamemode"], str) and GAMEMODE_RE.fullmatch(s["gamemode"])):
                    die(f"{where}: Einstellung {s['key']}: gamemode muss ein Ordnername wie terrortown sein")
        stack_env = read_env(os.path.join(STACKS, name, ".env"))
        if stack_env and stack_env.get("GAME_IP") != str(ip):
            die(f"{where}: GAME_IP in stacks/{name}/.env ({stack_env.get('GAME_IP')}) weicht von games.yml ({ip}) ab")
    return cfg["games"]


def load_users():
    data = load_yaml(USERS_YML, default={"users": []})
    users = data.get("users") or []
    if not isinstance(users, list):
        die("users.yml: 'users' muss eine Liste sein")
    seen = set()
    for u in users:
        if not isinstance(u, dict):
            die("users.yml: ungültiger Eintrag")
        name = u.get("username")
        if not isinstance(name, str) or not USER_RE.fullmatch(name):
            die(f"users.yml: ungültiger Benutzername '{name}'")
        if name.lower() in seen:
            die(f"users.yml: Benutzer '{name}' doppelt")
        seen.add(name.lower())
        u.setdefault("group", "players")
        if u["group"] not in GROUPS:
            die(f"users.yml: Gruppe von '{name}' muss players oder admins sein")
        if not isinstance(u.get("hash"), str) or not u["hash"].startswith("$argon2"):
            die(f"users.yml: Benutzer '{name}' hat keinen gültigen Passwort-Hash")
    return users


# ------------------------------------------------------------------ generieren
def gen_core_env(cfg):
    lines = ["# generiert, nicht von Hand ändern",
             f"STACK_ROOT={ROOT}",
             f"TZ={os.environ.get('TZ', 'Europe/Berlin')}",
             f"GATEWAY_IP={cfg['gateway']['ip']}",
             f"GAMES_NETWORK={NETWORK}"]
    return "\n".join(lines) + "\n"


IPT_HELPERS = [
    "FAIL=0",
    'r() { iptables "$@" || { echo "$SELF: fehlgeschlagen: iptables $*" >&2; FAIL=1; }; }',
    'chain() { iptables -t "$1" -N "$2" 2>/dev/null; iptables -t "$1" -F "$2"; }',
    'hook() { iptables -t "$1" -C "$2" -j "$3" 2>/dev/null || r -t "$1" -I "$2" 1 -j "$3"; }',
    'unhook() { while iptables -t "$1" -D "$2" -j "$3" 2>/dev/null; do :; done; '
    'iptables -t "$1" -F "$3" 2>/dev/null; iptables -t "$1" -X "$3" 2>/dev/null; true; }',
]


def port_rules(games, fmt):
    out = []
    for g in games:
        out.append(f"    # {g['name']}")
        for p in g["ports"]:
            lo, hi, proto = parse_port(p, g["name"])
            dport = f"{lo}:{hi}" if hi != lo else str(lo)
            out.extend("    " + line for line in fmt(g, proto, dport))
    return out


def gen_gateway_forward(cfg, games):
    dash = cfg["dashboard"]["ip"]
    vps = cfg["gateway"]["vps_tunnel_ip"]
    out = [
        "#!/bin/sh",
        "# generiert aus games.yml. Läuft im Gateway-Container (PostUp/PostDown in wg0.conf).",
        "# Erneut mit 'up' aufgerufen lädt es die Regeln neu, ohne den Tunnel zu trennen.",
        'SELF=forward.sh; ACTION="${1:-up}"; WG=wg0; LAN=eth0',
        *IPT_HELPERS,
        'case "$ACTION" in',
        "  up)",
        "    chain filter GS_FWD; chain nat GS_PRE; chain nat GS_POST; chain mangle GS_MSS",
        "    r -A GS_FWD -i $LAN -o $WG -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT",
        "    r -t nat -A GS_POST -o $LAN -m conntrack --ctstate DNAT -j MASQUERADE",
        f"    # Dashboard: nur der Reverse-Proxy auf dem VPS ({vps}) -> {dash}:1337",
        f"    r -t nat -A GS_PRE -i $WG -s {vps} -p tcp --dport 1337 -j DNAT --to-destination {dash}:1337",
        f"    r -A GS_FWD -i $WG -o $LAN -s {vps} -d {dash} -p tcp --dport 1337 -j ACCEPT",
    ]
    out += port_rules(games, lambda g, proto, dport: [
        f"r -t nat -A GS_PRE -i $WG -p {proto} --dport {dport} -j DNAT --to-destination {g['ip']}",
        f"r -A GS_FWD -i $WG -o $LAN -d {g['ip']} -p {proto} --dport {dport} -j ACCEPT",
    ])
    out += [
        "    # MSS-Clamping für TCP durch den Tunnel (optional, Fehler sind nicht schlimm)",
        "    iptables -t mangle -A GS_MSS -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu 2>/dev/null"
        " || echo \"$SELF: MSS-Clamping nicht verfügbar\"",
        "    hook filter FORWARD GS_FWD; hook nat PREROUTING GS_PRE; hook nat POSTROUTING GS_POST",
        "    hook mangle FORWARD GS_MSS",
        "    r -P FORWARD DROP",
        "    ;;",
        "  down)",
        "    unhook filter FORWARD GS_FWD; unhook nat PREROUTING GS_PRE; unhook nat POSTROUTING GS_POST",
        "    unhook mangle FORWARD GS_MSS",
        "    ;;",
        '  *) echo "Aufruf: $SELF up|down"; exit 2 ;;',
        "esac",
        'echo "$SELF $ACTION fertig"',
        'exit $FAIL',
    ]
    return "\n".join(out) + "\n"


def gen_vps_rules(cfg, games):
    gw = cfg["gateway"]
    if str(gw["vps_public_if"]) == "auto":
        pub = "PUB=$(ip -4 route show default | sed -n 's/.* dev \\([^ ]*\\).*/\\1/p' | head -n 1)"
    else:
        pub = f"PUB={gw['vps_public_if']}"
    out = [
        "#!/bin/sh",
        "# generiert aus games.yml (gameserver-stack). Auf dem VPS als /etc/wireguard/gs-forward.sh ablegen.",
        "# Gestartet wird es von gs-forward.service nach wg-quick@wg0 (das legt der Befehl aus dem Dashboard",
        "# an). PostUp in wg0.conf geht unter Ubuntu ab 26.04 nicht, AppArmor verbietet wg-quick eigene Skripte.",
        f"# Der Peer-Eintrag des Unraid-Clients braucht: AllowedIPs = {gw['tunnel_ip']}/32",
        "# Nach einer Änderung die neue Datei hierher kopieren und '/etc/wireguard/gs-forward.sh up'",
        "# ausführen. Das lädt die Regeln neu, der Tunnel bleibt dabei stehen.",
        'SELF=gs-forward.sh; ACTION="${1:-up}"; WG=wg0',
        f"CLIENT={gw['tunnel_ip']}",
        pub,
        'if [ -z "$PUB" ]; then echo "$SELF: öffentliches Interface nicht gefunden, in games.yml'
        ' gateway.vps_public_if setzen" >&2; exit 1; fi',
        *IPT_HELPERS,
        'case "$ACTION" in',
        "  up)",
        "    sysctl -q -w net.ipv4.ip_forward=1",
        "    chain filter GS_FWD; chain nat GS_PRE; chain nat GS_POST",
        "    r -A GS_FWD -o $WG -d $CLIENT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT",
        "    r -A GS_FWD -i $WG -o $PUB -s $CLIENT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT",
    ]
    out.append("    # Feste Bereiche für alle Spiele. Welches Spiel welchen Port bekommt, entscheidet das Gateway")
    out.append("    # auf Unraid. Neue Spiele brauchen deshalb hier keine Änderung.")
    for spec in gw["public_ports"]:
        lo, hi, proto = parse_port(spec, "gateway.public_ports")
        dport = f"{lo}:{hi}" if hi != lo else str(lo)
        out += [f"    r -t nat -A GS_PRE -i $PUB -p {proto} --dport {dport} -j DNAT --to-destination $CLIENT",
                f"    r -A GS_FWD -i $PUB -o $WG -d $CLIENT -p {proto} --dport {dport} -m conntrack --ctstate DNAT -j ACCEPT"]
    out += [
        "    # Alles andere, was über den VPS in den Tunnel zu Unraid will, wird verworfen.",
        "    # Das Dashboard erreicht nur Caddy auf dem VPS selbst.",
        "    r -A GS_FWD -o $WG -d $CLIENT -j DROP",
        "    # Antworten finden über den Tunnel zurück; Spieler erscheinen im Spiel mit einer internen IP",
        "    r -t nat -A GS_POST -o $WG -d $CLIENT -m conntrack --ctstate DNAT -j MASQUERADE",
        "    hook filter FORWARD GS_FWD; hook nat PREROUTING GS_PRE; hook nat POSTROUTING GS_POST",
        "    ;;",
        "  down)",
        "    unhook filter FORWARD GS_FWD; unhook nat PREROUTING GS_PRE; unhook nat POSTROUTING GS_POST",
        "    ;;",
        '  *) echo "Aufruf: $SELF up|down"; exit 2 ;;',
        "esac",
        'echo "$SELF $ACTION fertig"',
        "exit $FAIL",
    ]
    return "\n".join(out) + "\n"


def python_cmd(*args):
    return [os.path.join(GS_HOME, "venv", "bin", "python"), os.path.join(GS_HOME, "app", "gs.py"), *args]


def acl_name(kind, g):
    return f"{kind}_{g['name'].replace('-', '_')}"


def template_choices():
    out = []
    for t in list_templates():
        gdef = load_yaml(os.path.join(find_template(t), "game.yml"), default={})
        title = gdef.get("title", t)
        out.append({"value": t, "title": title if isinstance(title, str) and TITLE_RE.fullmatch(title) else t})
    return out


def setting_argument(s, current, name="wert"):
    stype = s.get("type", "choice")
    arg = {"name": name, "title": s["title"]}
    if stype == "bool":
        arg["type"] = "checkbox"
        arg["default"] = "1" if current == bool_values(s)[0] else "0"
    elif stype == "choice":
        vals = choice_values(s)
        arg["choices"] = [{"value": v, "title": t} for v, t in vals]
        if current in dict(vals):
            arg["default"] = current
    elif stype == "text":
        arg["type"] = f"regex:{s['pattern']}"
        arg["description"] = pattern_hint(s["pattern"])
        if current is not None and re.fullmatch(s["pattern"], current):
            arg["default"] = current
        sug = [(str(c["value"]), str(c.get("title") or c["value"])) if isinstance(c, dict) else (str(c), str(c))
               for c in s.get("suggestions") or []]
        if sug:
            # Auswahlliste zum Antippen, eigene Eingaben bleiben möglich
            arg["suggestions"] = dict(sug)
    else:
        arg["type"] = "password"  # wird von OliveTin in Protokollen geschwärzt
        arg["description"] = "Leer lassen, um es nicht zu ändern. " + pattern_hint(s["pattern"])
    if s.get("description"):
        arg["description"] = (s["description"] + " " + arg.get("description", "")).strip()
    return arg


def settings_action_args(settings, stack_env, cfg, extra_suggestions=None, replace=None):
    """Ein Formular für mehrere Einstellungen: Argumente s_<key> und die passenden KEY=... für game.sh.
    Platzhalter wie {SERVERFILES_DIR} in den Erklärtexten werden mit den Werten des Spiels gefüllt.
    extra_suggestions: {KEY: [Wert, ...]}, ergänzt die Vorschläge der Vorlage. replace: {KEY: fertiges Argument},
    ersetzt das Feld der Vorlage, z.B. durch die Liste der Maps, die der Server hat."""
    args, pairs = [], []
    for st in settings:
        an = "s_" + st["key"].lower()
        if st["key"] in (replace or {}):
            args.append(dict(replace[st["key"]], name=an, title=st["title"]))
            pairs.append(f"{st['key']}={{{{ {an} }}}}")
            continue
        if st.get("description"):
            # OliveTin zeigt Beschreibungen als HTML, eingesetzte Werte aus der .env deshalb entschärfen
            st = dict(st, description=html.escape(render_info(st["description"], stack_env, cfg), quote=False))
        have = {str(c["value"] if isinstance(c, dict) else c) for c in st.get("suggestions") or []}
        more = [v for v in (extra_suggestions or {}).get(st["key"], [])
                if st.get("type") == "text" and re.fullmatch(st["pattern"], v) and v not in have]
        if more:
            st = dict(st, suggestions=list(st.get("suggestions") or []) + more)
        args.append(setting_argument(st, stack_env.get(st["key"]), an))
        pairs.append(f"{st['key']}={{{{ {an} }}}}")
    return args, pairs


def gen_dashboard(cfg, games, users):
    """OliveTin-Konfiguration. Reiter: Spiele (jeder sieht nur seine Spiele), Verwaltung (Admins), Konto.

    Rechte pro Spiel: spiel_<name> (mitspielen) und leitung_<name> (alle Einstellungen, Admin-Infos).
    Admins stecken in beiden. Ausgeblendete Spiele verschwinden samt Karte, weil die Statusdaten
    (Entity) dasselbe Recht verlangen."""
    title = cfg["dashboard"]["title"]
    game_sh = os.path.join(GS_HOME, "bin", "game.sh")
    perms = {"view": True, "exec": True, "logs": True}
    players = [u["username"] for u in users if u["group"] == "players"]
    ot = {
        "listenAddressSingleHTTPFrontend": "0.0.0.0:1337",
        "pageTitle": title,
        "themeName": THEME,
        "enableCustomJs": True,
        "showNewVersions": False,
        "checkForUpdates": False,
        "authRequireGuestsToLogin": True,
        "authLocalUsers": {
            "enabled": True,
            "users": [{"username": u["username"], "password": u["hash"], "usergroup": u["group"]} for u in users],
        },
        "defaultPolicy": {"showDiagnostics": False, "showLogList": False, "showVersionNumber": False},
        "accessControlLists": [
            {"name": "konto", "matchUsergroups": list(GROUPS), "permissions": perms},
            {"name": "admins", "matchUsergroups": ["admins"], "permissions": perms,
             "policy": {"showDiagnostics": True, "showLogList": True, "showVersionNumber": True}},
        ],
        "actions": [],
        "entities": [],
        "dashboards": [],
    }
    actions = ot["actions"]

    def action(title_, icon, acl, exec_, timeout, arguments=None):
        a = {"title": title_, "icon": icon, "acls": [acl], "exec": exec_, "timeout": timeout}
        if arguments:
            a["arguments"] = arguments
        actions.append(a)
        return {"title": title_}

    game_cards = []
    for g in games:
        t, n = g["title"], g["name"]
        ent, spiel, leit = "g_" + n.replace("-", "_"), acl_name("spiel", g), acl_name("leitung", g)
        leaders = [u for u in g.get("leaders") or [] if u in players]
        hidden = [u for u in g.get("hidden_for") or [] if u in players and u not in leaders]
        acl_spiel = {"name": spiel, "matchUsergroups": ["admins"], "permissions": perms}
        if hidden:
            acl_spiel["matchUsernames"] = [u for u in players if u not in hidden]
        else:
            acl_spiel["matchUsergroups"] = ["players", "admins"]
        acl_leit = {"name": leit, "matchUsergroups": ["admins"], "permissions": perms}
        if leaders:
            acl_leit["matchUsernames"] = leaders
        ot["accessControlLists"] += [acl_spiel, acl_leit]
        ot["entities"].append({"file": os.path.join(DASH_DIR, "entities", f"{n}.json"), "name": ent, "acls": [spiel]})

        stack_env = read_env(os.path.join(STACKS, n, ".env"))
        items = [{"type": "display",
                  "title": (f"<strong>{{{{ {ent}.StateText }}}}</strong><br/>"
                            f"Spieler: {{{{ {ent}.Players }}}} · Map: {{{{ {ent}.Map }}}}<br/>"
                            f"RAM: {{{{ {ent}.Ram }}}}<br/><strong>{{{{ {ent}.Warning }}}}</strong><br/>"
                            f"<small>Stand {{{{ {ent}.Updated }}}}</small>")}]
        items.append(action(f"Start {t}", "▶️", spiel, [game_sh, "start", n], 900))
        items.append(action(f"Stop {t}", "⏹️", spiel, [game_sh, "stop", n], 300))
        info = g.get("info") or []
        if info:
            items.append(action(f"Server-Infos · {t}", "ℹ️", spiel, python_cmd("info", n, "spieler"), 30))
        lead_items = []
        settings = g.get("settings") or []
        mine = [st for st in settings if st.get("role", "spieler") == "spieler"]
        # Wer nur mitspielt, sieht ein Formular mit den Einstellungen für alle (z.B. Map). Die Spielleitung
        # sieht stattdessen eines mit allen Einstellungen. Eigene Liste, damit Leitung und Admins nicht
        # zwei Einstellungs-Knöpfe sehen.
        plain = [u for u in players if u not in leaders and u not in hidden]
        ws = load_workshop(n) if g.get("workshop") == "garrysmod" else []
        extra, replace = {}, {}
        if g.get("workshop") == "garrysmod":
            replace["MAP"] = map_argument(n, ws, stack_env.get("MAP", ""))
        for st in settings:
            if st.get("version_of") == "minecraft":
                extra[st["key"]] = minecraft_versions()
        if mine and plain:
            mit = acl_name("mit", g)
            ot["accessControlLists"].append({"name": mit, "matchUsernames": plain, "permissions": perms})
            fargs, pairs = settings_action_args(mine, stack_env, cfg, extra, replace)
            items.append(action(f"Einstellungen · {t}", "⚙️", mit,
                                [game_sh, "settings", n, "spieler", *pairs], 600, fargs))
        if settings:
            fargs, pairs = settings_action_args(settings, stack_env, cfg, extra, replace)
            lead_items.append(action(f"Alle Einstellungen · {t}", "⚙️", leit,
                                     [game_sh, "settings", n, "leitung", *pairs], 600, fargs))
        if g.get("whitelist") == "minecraft":
            name_arg = {"name": "spielername", "title": "Minecraft-Name", "type": f"regex:{MC_NAME_RE.pattern}",
                        "description": "Java-Profilname, 3 bis 16 Zeichen: Buchstaben, Ziffern und _"}
            items.append(action(f"Spieler freischalten · {t}", "➕", spiel,
                                [game_sh, "whitelist", n, "add", "{{ spielername }}"], 60, [name_arg]))
            items.append(action(f"Freigeschaltete Spieler · {t}", "📋", spiel, [game_sh, "whitelist", n, "list"], 30))
            lead_items.append(action(f"Spieler entfernen · {t}", "➖", leit,
                                     [game_sh, "whitelist", n, "remove", "{{ spielername }}"], 60, [dict(name_arg)]))
        if g.get("workshop") == "garrysmod":
            # Nur Admins: Workshop-Inhalte laufen als Lua-Code auf dem Server und bei allen Spielern
            lead_items.append(action(
                f"Workshop-Sammlung hinzufügen · {t}", "🧩", "admins", [game_sh, "workshop", n, "add", "{{ link }}"], 900,
                [{"name": "link", "title": "Link oder ID", "type": f"regex:{WORKSHOP_LINK_RE}",
                  "description": "Link zur Sammlung (oder zu einem einzelnen Addon) im Steam Workshop von Garry's Mod, "
                                 "z.B. https://steamcommunity.com/sharedfiles/filedetails/?id=123456789. "
                                 "Die Sammlung muss öffentlich oder nicht gelistet sein. Sie ist danach gleich aktiv."}]))
            if ws:
                wargs, wpairs = [], []
                for e in ws:
                    # OliveTin zeigt Beschreibungen als HTML: Link zur Seite im Workshop, um vorher reinzusehen.
                    # Die ID besteht nur aus Ziffern (WORKSHOP_ID_RE).
                    wargs.append({"name": f"w_{e['id']}", "title": workshop_label(e), "type": "checkbox",
                                  "default": "1" if e["active"] else "0",
                                  "description": f'<a href="{WORKSHOP_URL}{e["id"]}" target="_blank" '
                                                 f'rel="noopener noreferrer">Im Steam Workshop ansehen</a>'})
                    wpairs.append(f"{e['id']}={{{{ w_{e['id']} }}}}")
                wargs.append({"name": "entfernen", "title": "Sammlung entfernen",
                              "choices": [{"value": "-", "title": "keine"}] +
                                         [{"value": e["id"], "title": workshop_label(e)} for e in ws],
                              "default": "-"})
                wargs[0]["description"] += (" · Angehakt = aktiv: Der Server lädt sie beim Start, Spieler laden sie "
                                            "beim Beitreten. Läuft der Server, startet er dafür neu.")
                lead_items.append(action(f"Workshop-Sammlungen · {t}", "🧩", "admins",
                                         [game_sh, "workshop", n, "set", *wpairs, "entfernen={{ entfernen }}"], 900, wargs))
        if g.get("accept"):
            lead_items.append(action(f"{g['accept']['title']} · {t}", "✅", leit, python_cmd("accept", n), 30))
        lead_items.insert(0, action(f"Admin-Infos · {t}", "🔐", leit, python_cmd("info", n, "leitung"), 30))
        lead_items.append(action(f"Neustart und Update · {t}", "🔄", leit, [game_sh, "restart", n], 900))
        game_cards.append({"title": t, "type": "fieldset", "entity": ent, "contents": items + lead_items})

    # Verwaltung (nur Admins)
    adm = []
    tpl = template_choices()
    game_choices = [{"value": g["name"], "title": f"{g['title']} ({g['name']})"} for g in games]
    name_desc = "Kleinbuchstaben, Ziffern, - und _, z.B. minecraft2. Wird Ordner- und Containername."
    server = []
    total = host_ram_gb()
    ram_arg = {"name": "ram", "title": "RAM-Grenze (GB)", "type": f"regex:{RAM_RE.pattern}",
               "default": str(RAM_DEFAULT_GB),
               "description": "So viel Arbeitsspeicher darf der Server höchstens nutzen. Erreicht er die Grenze, beendet "
                              "Docker nur diesen Server. 0 = keine Grenze." + (f" Unraid hat etwa {total} GB." if total else "")}
    if tpl:
        server.append(action("Neuen Server anlegen", "🆕", "admins",
                             python_cmd("dash-add-game", "{{ vorlage }}", "{{ name }}", "{{ ram }}", "{{ uebernehmen }}"),
                             1800, [{"name": "vorlage", "title": "Spiel", "choices": tpl},
                                    {"name": "name", "title": "Name", "type": f"regex:{GAME_RE.pattern}",
                                     "description": name_desc}, dict(ram_arg),
                                    {"name": "uebernehmen", "title": "Vorhandene Spieldaten übernehmen",
                                     "type": "checkbox", "default": "0",
                                     "description": f"Nur ankreuzen, wenn in {DATA_ROOT}/<Name> schon ein Spielstand "
                                                    "liegt, den dieser Server weiterführen soll."}]))
    if games:
        now = ", ".join(f"{g['name']} {ram_text(read_env(os.path.join(STACKS, g['name'], '.env')).get('MEM_LIMIT'))}"
                        for g in games)
        server.append(action("RAM-Grenze ändern", "🧠", "admins", [game_sh, "ram", "{{ spiel }}", "{{ ram }}"], 300,
                             [{"name": "spiel", "title": "Server", "choices": game_choices},
                              dict(ram_arg, description=f"Jetzt: {now}. Ein laufender Server startet dafür neu. "
                                                        "0 = keine Grenze." + (f" Unraid hat etwa {total} GB." if total else ""))]))
    if games:
        server.append(action("Server auf neue Vorlage bringen", "⬆️", "admins",
                             python_cmd("dash-template-update", "{{ spiel }}"), 300,
                             [{"name": "spiel", "title": "Server", "choices": game_choices,
                               "description": "Nach einem Update von gameserver-stack: holt neue Einstellungen und Knöpfe "
                                              "für diesen Server ins Dashboard. Alle Werte und der Spielstand bleiben. "
                                              "Die docker-compose.yml wird durch die der Vorlage ersetzt, die bisherige "
                                              "liegt danach als Sicherung im Stack-Ordner."}]))
        server.append(action("Server entfernen", "🗑️", "admins",
                             python_cmd("dash-remove-game", "{{ spiel }}", "{{ bestaetigung }}"), 300,
                             [{"name": "spiel", "title": "Server", "choices": game_choices},
                              {"name": "bestaetigung", "title": "Name zur Bestätigung", "type": f"regex:{GAME_RE.pattern}",
                               "description": "Den Namen in Klammern genau eintippen. Die Spieldaten bleiben erhalten."}]))
    adm.append(vps_fieldset(cfg, action, game_sh, ot))
    adm.append({"title": "Server", "type": "fieldset", "contents": server})
    access = []
    player_choices = [{"value": u, "title": u} for u in players]
    if games and player_choices:
        access.append(action("Zugriff festlegen", "🔑", "admins",
                             python_cmd("set-access", "{{ spiel }}", "{{ benutzer }}", "{{ rolle }}"), 60,
                             [{"name": "spiel", "title": "Spiel", "choices": game_choices},
                              {"name": "benutzer", "title": "Benutzer", "choices": player_choices},
                              {"name": "rolle", "title": "Rolle",
                               "choices": [{"value": k, "title": v} for k, v in ACCESS_ROLES.items()]}]))
    access.append(action("Zugriffe anzeigen", "👥", "admins", python_cmd("show-access"), 30))
    adm.append({"title": "Wer sieht was", "type": "fieldset", "contents": access})
    accounts = [action("Benutzer anlegen", "👤", "admins", python_cmd("dash-add-user", "{{ benutzername }}", "{{ gruppe }}"),
                       60, [{"name": "benutzername", "title": "Benutzername", "type": f"regex:{USER_RE.pattern}",
                             "description": "Buchstaben, Ziffern, Punkt, - und _. Beim Anmelden zählt die Schreibweise."},
                            {"name": "gruppe", "title": "Gruppe",
                             "choices": [{"value": "players", "title": "Spieler"}, {"value": "admins", "title": "Admin"}]},
                            {"name": "passwort", "title": "Passwort", "type": "password",
                             "description": f"Mindestens {MIN_PASSWORD} Zeichen. Der Benutzer kann es später selbst ändern."},
                            {"name": "wiederholen", "title": "Wiederholen", "type": "password"}])]
    if users:
        accounts.append(action("Benutzer löschen", "❌", "admins", python_cmd("dash-del-user", "{{ benutzer }}"), 60,
                               [{"name": "benutzer", "title": "Benutzer",
                                 "choices": [{"value": u["username"], "title": f"{u['username']} ({u['group']})"}
                                             for u in users]}]))
    accounts.append(action("Benutzer anzeigen", "📇", "admins", python_cmd("list-users"), 30))
    adm.append({"title": "Benutzer", "type": "fieldset", "contents": accounts})

    konto = [action("Passwort ändern", "🔑", "konto", python_cmd("self-passwd"), 60,
                    [{"name": "neues_passwort", "title": "Neues Passwort", "type": "password",
                      "description": f"Mindestens {MIN_PASSWORD} Zeichen. Danach neu anmelden."},
                     {"name": "wiederholen", "title": "Wiederholen", "type": "password"}])]
    for a in actions:
        a["onclick"] = "execution-dialog"  # Ausgabe (z.B. Fehlermeldungen) direkt anzeigen
        # Alle Knöpfe stehen in den Reitern. Ohne hidden zeigt OliveTin die Knöpfe aus den Spielkarten
        # zusätzlich im Standard-Reiter "Actions". hidden wirkt nur auf diese Liste, nicht auf die Rechte.
        a["hidden"] = True
    if not game_cards:
        game_cards = [{"type": "display", "title": "Noch keine Server. Admins legen sie unter Verwaltung an."}]
    ot["dashboards"] = [
        {"title": "Spiele", "contents": game_cards},
        {"title": "Verwaltung", "acls": ["admins"], "contents": adm},
        {"title": "Konto", "contents": [{"title": "Konto", "type": "fieldset", "contents": konto}]},
    ]
    return CONFIG_MARK + "\n" + yaml.safe_dump(ot, allow_unicode=True, sort_keys=False, width=200)


def vps_fieldset(cfg, action, game_sh, ot):
    """Karte VPS-Verbindung: Status und Befehl (vom Watcher in entities/vps.json), Einrichten, Prüfen."""
    ot["entities"].append({"file": VPS_ENTITY, "name": "vps", "acls": ["admins"]})
    w = vps.parse_wg_conf(read_text(os.path.join(WG_DIR, "wg0.conf")) or "")
    domain = cfg["gateway"].get("dashboard_domain") or ""
    if domain.endswith(".sslip.io") or "ip" not in w:
        mode = "sslip"
    else:
        mode = "domain" if domain else "aus"
    form = [
        {"name": "vps_ip", "title": "IP-Adresse des VPS", "type": r"regex:[0-9]{1,3}(\.[0-9]{1,3}){3}",
         "default": w.get("ip", ""), "description": "Öffentliche IPv4 deines VPS, z.B. 203.0.113.10"},
        {"name": "wg_port", "title": "WireGuard-Port (UDP)", "type": "regex:[0-9]{1,5}",
         "default": str(w.get("port", 51820)),
         "description": "Beliebiger freier UDP-Port, der in der Firewall des VPS-Anbieters frei sein muss."},
        {"name": "dashboard", "title": "Dashboard im Internet", "default": mode,
         "choices": [{"value": k, "title": v} for k, v in vps.DASHBOARD_MODES.items()],
         "description": "Über sslip.io: Adresse wie https://203-0-113-10.sslip.io, nichts einzurichten. "
                        "Eigene Domain: deren A-Record muss auf den VPS zeigen. "
                        "Nur im Heimnetz: Dashboard nicht aus dem Internet erreichbar."},
        {"name": "domain", "title": "Eigene Domain", "type": "regex:[A-Za-z0-9.-]{0,253}",
         "default": domain if mode == "domain" else "",
         "description": "Nur bei 'Eigene Domain', z.B. spiele.example.de. Ihr A-Record muss auf die IP des VPS zeigen."},
        {"name": "neue_schluessel", "title": "Neue Schlüssel erzeugen", "type": "checkbox", "default": "0",
         "description": "Nur nötig, um eine alte Verbindung (z.B. aus Version 1) zu ersetzen oder wenn ein Schlüssel "
                        "in falsche Hände geraten ist. Danach muss der neue Befehl auf dem VPS laufen."},
    ]
    items = [{"type": "display", "title": vps.STATUS_TEMPLATE, "cssClass": "gs-wide"},
             action("VPS verbinden", "🛰️", "admins",
                    python_cmd("vps-setup", "--", "{{ vps_ip }}", "{{ wg_port }}", "{{ dashboard }}", "{{ domain }}",
                               "{{ neue_schluessel }}"), 300, form),
             action("Befehl für den VPS anzeigen", "📋", "admins", python_cmd("vps-command"), 30),
             action("Verbindung prüfen", "🩺", "admins", python_cmd("vps-check"), 60),
             action("Gateway neu starten", "🔁", "admins", [game_sh, "gateway", "restart"], 120)]
    return {"title": "VPS-Verbindung", "type": "fieldset", "entity": "vps", "cssClass": "gs-wide", "contents": items}


def gen_watcher_cfg(cfg, games):
    return json.dumps({
        "interval_seconds": cfg["watcher"]["interval_seconds"],
        "default_idle_minutes": cfg["watcher"]["default_idle_minutes"],
        "games": [{"name": g["name"], "title": g["title"], "ip": str(g["ip"]),
                   "query": g.get("query") or {"type": "none"}, "map_key": g.get("map_key", "MAP"),
                   "idle_minutes": g.get("idle_minutes", cfg["watcher"]["default_idle_minutes"]),
                   **({"maps_report": GMOD_MAPS_REPORT} if g.get("workshop") == "garrysmod" else {})} for g in games],
    }, ensure_ascii=False, indent=1) + "\n"


def placeholder_entity(g):
    return json.dumps({"Name": g["name"], "Title": g["title"], "State": "unknown", "StateText": "Unbekannt",
                       "Players": "-", "Map": "-", "Ram": "-", "Warning": "", "Updated": "-"}, ensure_ascii=False) + "\n"


def read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def structure_digest(config_text):
    """Alles außer der Benutzerliste. Ändert sich das, startet das Dashboard neu (OliveTin übernimmt
    beim Neuladen nicht jede Strukturänderung zuverlässig)."""
    try:
        d = yaml.safe_load(config_text) or {}
    except yaml.YAMLError:
        return ""
    d.pop("authLocalUsers", None)
    for a in d.get("actions") or []:  # aktuelle Werte als Vorbelegung: Neuladen reicht, kein Neustart
        for arg in a.get("arguments") or []:
            if isinstance(arg, dict):
                arg.pop("default", None)
    return hashlib.sha256(json.dumps(d, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def request_dashboard_restart(revoke=()):
    data = {"revoke": []}
    old = read_text(RESTART_FLAG)
    if old:
        with contextlib.suppress(ValueError):
            data = json.loads(old)
    data["revoke"] = sorted(set(data.get("revoke") or []) | set(revoke))
    write_file(RESTART_FLAG, json.dumps(data) + "\n", 0o600)


def generate():
    """Alle Dateien aus games.yml und users.yml erzeugen. Aufrufer hält lock()."""
    need_root()
    cfg = load_cfg()
    games = validate(cfg)
    users = load_users()
    for g in games:
        p = os.path.join(DASH_DIR, "entities", f"{g['name']}.json")
        if '"Warning"' not in (read_text(p) or ""):   # fehlt oder von einer Version ohne RAM-Anzeige
            write_file(p, placeholder_entity(g))
    write_file(os.path.join(GEN, "watcher.json"), gen_watcher_cfg(cfg, games))
    write_file(os.path.join(GEN, "core.env"), gen_core_env(cfg))
    write_file(os.path.join(GEN, "gateway", "forward.sh"), gen_gateway_forward(cfg, games), 0o755)
    vps_path = os.path.join(GEN, "vps", "gs-forward.sh")
    vps_old, vps_new = read_text(vps_path), gen_vps_rules(cfg, games)
    write_file(vps_path, vps_new, 0o755)
    if not update_vps_info(cfg, games) and vps_old is not None and vps_old != vps_new:
        log("Das Weiterleitungs-Skript für den VPS hat sich geändert. Neu auf den VPS kopieren "
            "(gs vps-rules) und dort '/etc/wireguard/gs-forward.sh up' ausführen.")
    write_file(os.path.join(DASH_DIR, "custom-webui", "themes", THEME, "theme.css"), THEME_CSS)
    write_file(os.path.join(DASH_DIR, "custom-webui", "custom.js"), CUSTOM_JS)
    cfg_path = os.path.join(DASH_DIR, "config.yaml")
    old_cfg, new_cfg = read_text(cfg_path), gen_dashboard(cfg, games, users)
    write_file(cfg_path, new_cfg, 0o600)
    if old_cfg and old_cfg.startswith(CONFIG_MARK) and structure_digest(old_cfg) != structure_digest(new_cfg):
        request_dashboard_restart()
    if not os.path.exists(VPS_ENTITY):
        write_file(VPS_ENTITY, json.dumps(vps.status_entity(Title="Wird geprüft …"), ensure_ascii=False) + "\n", 0o600)
        poke_watcher()
    if not users:
        log("Noch keine Dashboard-Benutzer. Im Unraid-Template Admin-Name und -Passwort eintragen "
            "oder im Terminal: gs user add <name> admins")
    return cfg, games, users


def cmd_generate(args):
    with lock():
        _, games, users = generate()
    log(f"Generiert: {len(games)} Spiel(e), {len(users)} Benutzer")


def cmd_vps_rules(args):
    need_root()
    cfg = load_cfg()
    print(gen_vps_rules(cfg, validate(cfg)), end="")


# ------------------------------------------------------------------ VPS-Verbindung
def poke_watcher():
    with contextlib.suppress(OSError):
        write_file(WATCHER_POKE, "")


def load_json(path):
    try:
        data = json.loads(read_text(path) or "null")
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


def vps_keys():
    """(Werte aus wg0.conf, privater Schlüssel des VPS), wenn die Verbindung über das Dashboard
    eingerichtet wurde und zusammenpasst, sonst None."""
    conf = read_text(os.path.join(WG_DIR, "wg0.conf"))
    key = (read_text(VPS_KEY) or "").strip()
    if not conf or not key:
        return None
    w = vps.parse_wg_conf(conf)
    if not (w["ours"] and vps.valid_key(key) and vps.valid_key(w.get("private_key")) and "ip" in w):
        return None
    if w.get("publickey") != vps.pubkey(key):
        log("WARNUNG: wireguard/wg0.conf passt nicht zu wireguard/vps.key. Im Dashboard 'VPS verbinden' "
            "mit Haken bei 'Neue Schlüssel' ausführen.")
        return None
    return w, key


def gen_vps_command(cfg, games):
    """Befehl, der den VPS vollständig einrichtet, oder None, wenn nichts eingerichtet ist."""
    found = vps_keys()
    if not found:
        return None
    w, vps_key = found
    gw = cfg["gateway"]
    domain = gw.get("dashboard_domain") or ""
    rules = vps.firewall_rules(gw["public_ports"], w["port"], domain)
    script = vps.setup_script(
        forward_sh=gen_vps_rules(cfg, games),
        wg_conf=vps.server_conf(vps_key, gw["vps_tunnel_ip"], w["port"], vps.pubkey(w["private_key"]),
                                gw["tunnel_ip"]),
        port=w["port"], domain=domain, tunnel_ip=str(gw["tunnel_ip"]), firewall=vps.firewall_text(rules))
    return {"command": vps.one_liner(script), "script": script, "endpoint": f"{w['ip']}:{w['port']}",
            "url": f"https://{domain}" if domain else "", "firewall": rules}


def update_vps_info(cfg, games):
    """generated/vps/command.json für den Watcher (Anzeige im Dashboard) schreiben.
    Gibt True zurück, wenn die Verbindung über das Dashboard eingerichtet ist."""
    info = gen_vps_command(cfg, games)
    old = load_json(VPS_INFO)
    if not info:
        if old is not None:
            os.unlink(VPS_INFO)
            poke_watcher()
        return False
    info.pop("script")
    same = bool(old) and all(old.get(k) == info[k] for k in ("command", "url", "endpoint"))
    info["since"] = old.get("since") if same and old.get("since") else time.strftime("%d.%m.%Y %H:%M")
    if old != info:
        write_file(VPS_INFO, json.dumps(info, ensure_ascii=False) + "\n", 0o600)
        poke_watcher()
    if old and not same:
        log("Der Befehl für den VPS hat sich geändert. Er steht im Dashboard unter Verwaltung, VPS-Verbindung "
            "(oder: gs vps-command). Einmal auf dem VPS ausführen.")
    return True


def cmd_vps_setup(args):
    """Vom Formular 'VPS verbinden': Schlüssel erzeugen oder behalten, wg0.conf fürs Gateway schreiben,
    Gateway neu starten und den Befehl für den VPS bereitstellen."""
    need_root()
    try:
        ip = vps.parse_vps_ip(args.ip)
        port = int(args.port) if str(args.port).strip().isdigit() else 0
        if not 1 <= port <= 65535:
            die(f"WireGuard-Port '{args.port}' ist keine Zahl zwischen 1 und 65535")
        domain = vps.dashboard_domain(args.mode, args.domain, ip)
    except ValueError as e:
        die(str(e))
    renew = str(args.renew).strip().lower() in ("1", "true", "ja", "yes", "--neue-schluessel")
    wg_path = os.path.join(WG_DIR, "wg0.conf")
    before = (load_json(VPS_INFO) or {}).get("command")
    with lock():
        cfg = load_cfg()
        games = validate(cfg)
        gw = cfg["gateway"]
        reserved = dict(RESERVED_PORTS)
        if ("udp", port) in reserved:
            die(f"Port {port}/udp ist schon belegt ({reserved[('udp', port)]})")
        if in_ranges(public_ranges(gw, reserved), port, port, "udp"):
            die(f"Port {port}/udp liegt in einem Bereich für Spiele (gateway.public_ports). Bitte einen anderen "
                f"wählen, z.B. 51820.")
        old_text = read_text(wg_path)
        old = vps.parse_wg_conf(old_text) if old_text else None
        if old and not old["ours"] and not renew:
            die("Es gibt schon eine WireGuard-Verbindung, die nicht über dieses Formular entstanden ist "
                "(z.B. aus Version 1). Zum Ersetzen den Haken bei 'Neue Schlüssel erzeugen' setzen. Danach "
                "muss der neue Befehl auf dem VPS laufen, vorher gibt es keine Verbindung.")
        found = None if renew else vps_keys()
        if found:
            client_key, vps_key = found[0]["private_key"], found[1]
        else:
            client_key, vps_key = vps.genkey(), vps.genkey()
            if old_text:
                backup = f"{wg_path}.vorher-{time.strftime('%Y%m%d-%H%M%S')}"
                write_file(backup, old_text, 0o600)
                log(f"Bisherige wg0.conf gesichert: wireguard/{os.path.basename(backup)}")
        os.makedirs(WG_DIR, mode=0o700, exist_ok=True)
        write_file(VPS_KEY, vps_key + "\n", 0o600)
        write_file(wg_path, vps.client_conf(client_key, gw["tunnel_ip"], gw["vps_tunnel_ip"],
                                            vps.pubkey(vps_key), ip, port), 0o600)
        old_ip = (old or {}).get("ip")

        def store(doc):
            g = doc.get("gateway")
            if not isinstance(g, dict):
                doc["gateway"] = g = {}
            if not g.get("public_host") or g.get("public_host") == old_ip:
                g["public_host"] = ip
            g["dashboard_domain"] = domain
        edit_games_yml(store)
        cfg = load_cfg()
        games = validate(cfg)
        generate()
        info = gen_vps_command(cfg, games)
        if not info:
            die("Der Befehl für den VPS ließ sich nicht erzeugen (siehe oben).")
        if not no_docker():
            apply_runtime(docker_client())
    poke_watcher()
    print(("Neue Schlüssel erzeugt. " if not found else "Schlüssel bleiben gleich. ")
          + f"Das Gateway verbindet sich ab jetzt mit {ip}:{port}.")
    print()
    if before and before == info["command"]:
        print("Der Befehl für den VPS ist derselbe wie vorher. Lief er schon, ist auf dem VPS nichts zu tun.")
        return
    print("So geht es weiter:")
    print("1. Dieses Fenster schließen. In der Karte VPS-Verbindung steht jetzt der Befehl für den VPS.")
    print("   Ins Feld klicken (markiert alles) und kopieren.")
    print(f"2. Am PC ein Terminal öffnen (Windows: PowerShell), ssh root@{ip} eingeben, anmelden und den")
    print("   Befehl einfügen, Enter. Er richtet den VPS komplett ein und wartet, bis sich Unraid meldet.")
    print("   Nach einer Neuinstallation des VPS meldet ssh 'REMOTE HOST IDENTIFICATION HAS CHANGED'. Dann einmal")
    print(f"   ssh-keygen -R {ip} eingeben und ssh erneut starten.")
    print("3. In der Firewall des VPS-Anbieters (IONOS: Netzwerk, Firewall-Richtlinien, Eingehend) brauchst du:")
    print(vps.firewall_text(info["firewall"], "     "))
    if domain:
        print(f"4. Danach ist das Dashboard unter https://{domain} erreichbar.")
    if before:
        print()
        print("Der VPS braucht diesen neuen Befehl einmal. Bis er dort gelaufen ist, steht die Verbindung.")


def cmd_vps_command(args):
    need_root()
    cfg = load_cfg()
    info = gen_vps_command(cfg, validate(cfg))
    if not info:
        die("Die VPS-Verbindung ist noch nicht über das Dashboard eingerichtet (Verwaltung, VPS verbinden).")
    if args.script:
        print(info["script"], end="")
        return
    print("Als root auf dem VPS einfügen (ssh root@" + info["endpoint"].split(":")[0] + "):")
    print()
    print(info["command"])
    print()


def gateway_wg(*wg_args):
    r = subprocess.run(["docker", "exec", "gs-gateway", "wg", "show", "wg0", *wg_args],
                       capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def human_bytes(n):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def https_check(domain):
    import urllib.error
    import urllib.request
    try:
        with urllib.request.urlopen(f"https://{domain}/", timeout=15) as r:
            return f"HTTPS:   OK     https://{domain} antwortet (Status {r.status})"
    except urllib.error.HTTPError as e:
        hint = " (der VPS erreicht das Dashboard nicht, Tunnel prüfen)" if e.code in (502, 504) else ""
        return f"HTTPS:   FEHLT  https://{domain} antwortet mit Status {e.code}{hint}"
    except Exception as e:
        return (f"HTTPS:   FEHLT  https://{domain} nicht erreichbar ({getattr(e, 'reason', e)}). Lief der Befehl "
                f"auf dem VPS? Sind TCP 80 und 443 in der Firewall frei?")


def cmd_vps_check(args):
    """Vom Knopf 'Verbindung prüfen': Tunnel, Domain und Dashboard von außen."""
    need_root()
    cfg = load_cfg()
    games = validate(cfg)
    w = vps.parse_wg_conf(read_text(os.path.join(WG_DIR, "wg0.conf")) or "")
    if "endpoint" not in w:
        die("Noch keine VPS-Verbindung eingerichtet. Unter Verwaltung auf 'VPS verbinden' klicken.")
    print(f"VPS: {w['endpoint']}")
    hs = gateway_wg("latest-handshakes")
    ok = False
    if hs is None:
        print("Tunnel:  FEHLT  Gateway läuft nicht oder WireGuard ist darin nicht aktiv (Gateway neu starten).")
    else:
        stamp = int((hs.split() + ["0", "0"])[1]) if hs.strip() else 0
        age = int(time.time()) - stamp
        ok = stamp > 0 and age < 180
        if ok:
            print(f"Tunnel:  OK     letzter Kontakt vor {age} s")
        elif stamp:
            print(f"Tunnel:  FEHLT  letzter Kontakt {time.strftime('%d.%m. %H:%M', time.localtime(stamp))}. "
                  f"Läuft der VPS? Ist UDP {w.get('port')} in seiner Firewall frei?")
        else:
            print(f"Tunnel:  FEHLT  noch nie verbunden. Lief der Befehl auf dem VPS? Ist UDP {w.get('port')} "
                  f"in der Firewall des Anbieters frei?")
        tr = (gateway_wg("transfer") or "").split()
        if ok and len(tr) >= 3 and tr[1].isdigit() and tr[2].isdigit():
            print(f"         empfangen {human_bytes(int(tr[1]))}, gesendet {human_bytes(int(tr[2]))}")
    domain = cfg["gateway"].get("dashboard_domain") or ""
    if domain:
        try:
            addrs = sorted({a[4][0] for a in socket.getaddrinfo(domain, 443, socket.AF_INET)})
        except OSError:
            addrs = []
        if w.get("ip") in addrs:
            print(f"Domain:  OK     {domain} zeigt auf {w['ip']}")
        elif addrs:
            print(f"Domain:  FALSCH {domain} zeigt auf {', '.join(addrs)} statt auf {w.get('ip')} (A-Record ändern)")
        else:
            print(f"Domain:  FEHLT  {domain} ist im DNS nicht zu finden (A-Record auf {w.get('ip')} anlegen)")
        print(https_check(domain) if addrs else "HTTPS:   geht erst, wenn die Domain gefunden wird")
    else:
        print("Dashboard: nur im Heimnetz (beim Einrichten so gewählt)")
    info = gen_vps_command(cfg, games)
    if info:
        print()
        print("Firewall beim VPS-Anbieter, eingehend:")
        print(vps.firewall_text(info["firewall"]))


# ------------------------------------------------------------------ docker
def docker_client():
    import docker
    try:
        client = docker.from_env(version="auto")
        client.ping()
        return client
    except Exception as e:
        die(f"Docker ist nicht erreichbar ({e}). Ist /var/run/docker.sock eingebunden?")


def clean_env():
    """Compose ohne die Variablen des Steuer-Containers aufrufen, sonst überschreiben sie Werte aus .env."""
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/root"}


def compose_core(*args):
    cmd = ["docker", "compose", "-p", PROJECT, "--env-file", os.path.join(GEN, "core.env"), "-f", CORE_COMPOSE, *args]
    return subprocess.run(cmd, env=clean_env()).returncode == 0


def ensure_network(client, subnet):
    import docker
    try:
        net = client.networks.get(NETWORK)
        cfgs = (net.attrs.get("IPAM") or {}).get("Config") or []
        if cfgs and cfgs[0].get("Subnet") != subnet:
            die(f"Docker-Netz {NETWORK} hat Subnetz {cfgs[0].get('Subnet')}, games.yml erwartet {subnet}. "
                f"Entweder network.subnet anpassen oder das Netz löschen (alle Spiele vorher stoppen).")
        return net
    except docker.errors.NotFound:
        pass
    try:
        ipam = docker.types.IPAMConfig(pool_configs=[docker.types.IPAMPool(subnet=subnet)])
        net = client.networks.create(NETWORK, driver="bridge", ipam=ipam, labels={"gs.role": "network"})
    except docker.errors.APIError as e:
        die(f"Docker-Netz {NETWORK} ({subnet}) konnte nicht angelegt werden: {e}. "
            f"Überschneidet sich das Subnetz mit einem anderen Docker-Netz? Dann network.subnet ändern.")
    log(f"Docker-Netz {NETWORK} ({subnet}) angelegt")
    return net


def self_container(client):
    import docker
    for ident in (socket.gethostname(), os.environ.get("GS_SELF", "gameserver-stack")):
        try:
            return client.containers.get(ident)
        except docker.errors.NotFound:
            continue
    return None


def connect_self(client, net, want):
    import docker
    me = self_container(client)
    if me is None:
        log("WARNUNG: eigener Container nicht gefunden, das Dashboard ist über den Tunnel nicht erreichbar")
        return
    cur = me.attrs["NetworkSettings"]["Networks"].get(NETWORK)
    if cur:
        have = (cur.get("IPAMConfig") or {}).get("IPv4Address") or cur.get("IPAddress")
        if have == want:
            return
    net.reload()
    for cid, info in (net.attrs.get("Containers") or {}).items():
        if info.get("IPv4Address", "").split("/")[0] == want and cid != me.id:
            log(f"FEHLER: {want} ist im Netz {NETWORK} schon von {info.get('Name')} belegt. "
                f"Das Dashboard ist über den Tunnel nicht erreichbar.")
            return
    try:
        if cur:
            net.disconnect(me, force=True)
        net.connect(me, ipv4_address=want)
        log(f"Steuer-Container mit {NETWORK} verbunden ({want})")
    except docker.errors.APIError as e:
        log(f"FEHLER: Verbindung mit {NETWORK} fehlgeschlagen: {e}")


def cmd_disconnect_self(args):
    """Beim Stoppen: Verbindung zum Spiele-Netz lösen. Löscht Unraid das Netz beim nächsten Docker-Start,
    startet der Steuer-Container trotzdem und legt es neu an."""
    import docker
    try:
        client = docker.from_env(version="auto")
        me = self_container(client)
        if me and NETWORK in me.attrs["NetworkSettings"]["Networks"]:
            client.networks.get(NETWORK).disconnect(me, force=True)
            log(f"Vom Netz {NETWORK} getrennt")
    except Exception as e:
        log(f"Trennen vom Netz {NETWORK} fehlgeschlagen: {e}")


def check_mount(client):
    me = self_container(client)
    if me is None:
        return True
    for m in me.attrs.get("Mounts", []):
        if os.path.normpath(m.get("Destination", "")) == ROOT:
            if os.path.normpath(m.get("Source", "")) != ROOT:
                log(f"FEHLER: Der Projektordner ist als {m.get('Source')} -> {ROOT} eingebunden. "
                    f"Host- und Containerpfad müssen gleich sein und STACK_ROOT genau diesem Pfad entsprechen.")
                return False
            return True
    log(f"FEHLER: {ROOT} ist nicht als eigener Ordner eingebunden. Host- und Containerpfad müssen gleich sein.")
    return False


def file_digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def gateway_started_at(client):
    import docker
    try:
        c = client.containers.get("gs-gateway")
        return c.attrs["State"].get("StartedAt") if c.status == "running" else None
    except docker.errors.NotFound:
        return None


def sync_gateway(client):
    wg = os.path.join(WG_DIR, "wg0.conf")
    if not os.path.exists(wg):
        log("Gateway nicht gestartet: noch keine VPS-Verbindung. Im Dashboard unter Verwaltung "
            "auf 'VPS verbinden' klicken.")
        return False
    # Schlüssel gehören root. Ältere Versionen ließen das Gateway als 99:100 laufen, das die Dateien
    # dann an den Unraid-Standardbenutzer übergab.
    for path in (WG_DIR, *(os.path.join(WG_DIR, f) for f in os.listdir(WG_DIR))):
        with contextlib.suppress(OSError):
            os.chmod(path, 0o700 if path == WG_DIR else 0o600)
        with contextlib.suppress(OSError):
            os.chown(path, 0, 0)
    text = read_text(wg) or ""
    missing = [w for w in ("up", "down")
               if not re.search(rf"(?m)^\s*Post{'Up' if w == 'up' else 'Down'}\s*=.*forward\.sh {w}\b", text)]
    if missing:
        log("Gateway nicht gestartet: In wireguard/wg0.conf fehlen unter [Interface] die Zeilen\n"
            "  PostUp = sh /config/forward/forward.sh up\n  PostDown = sh /config/forward/forward.sh down")
        return False
    fwd = os.path.join(GEN, "gateway", "forward.sh")
    stamp = os.path.join(GEN, "gateway", ".applied")
    want = f"{file_digest(fwd)} {file_digest(wg)}"
    have = (read_text(stamp) or "").strip()
    before = gateway_started_at(client)
    if not compose_core("up", "-d", "gateway"):
        log("FEHLER: Gateway konnte nicht gestartet werden (Ausgabe oben)")
        return False
    after = gateway_started_at(client)
    if before != after or want == have:
        pass  # frisch gestartet oder unverändert: Regeln sind aktuell
    elif have.split(" ")[-1:] != want.split(" ")[-1:]:
        log("wg0.conf geändert, Gateway wird neu gestartet")
        compose_core("restart", "gateway")
    else:
        r = subprocess.run(["docker", "exec", "gs-gateway", "sh", "/config/forward/forward.sh", "up"])
        if r.returncode != 0:
            log("Neuladen der Regeln fehlgeschlagen, Gateway wird neu gestartet")
            compose_core("restart", "gateway")
        else:
            log("Weiterleitungen im Gateway neu geladen, der Tunnel blieb stehen")
    write_file(stamp, want + "\n")
    return True


def migrate_v1(client):
    old_wg = os.path.join(ROOT, "core", "gateway", "wg_confs", "wg0.conf")
    new_wg = os.path.join(WG_DIR, "wg0.conf")
    if os.path.exists(old_wg) and not os.path.exists(new_wg):
        os.makedirs(WG_DIR, mode=0o700, exist_ok=True)
        shutil.copy2(old_wg, new_wg)
        os.chmod(new_wg, 0o600)
        log("Migration: WireGuard-Konfiguration nach wireguard/wg0.conf übernommen")
    for c in client.containers.list(all=True, filters={"label": "com.docker.compose.project=core"}):
        if c.name in ("gs-gateway", "gs-dashboard", "gs-watcher"):
            c.remove(force=True)
            log(f"Migration: alter Container {c.name} entfernt")
    if os.path.exists(os.path.join(ROOT, "gs")) and os.path.isdir(os.path.join(ROOT, "core")):
        log("Hinweis: Dateien der alten Version liegen noch im Projektordner. Aufräumen mit: gs cleanup-v1")


def ensure_files():
    if not os.path.exists(GAMES_YML):
        shutil.copy(os.path.join(GS_HOME, "games.example.yml"), GAMES_YML)
        log("games.yml angelegt")
    if not os.path.exists(USERS_YML):
        write_file(USERS_YML, "users: []\n", 0o600)
    os.makedirs(STACKS, exist_ok=True)
    os.makedirs(WG_DIR, mode=0o700, exist_ok=True)


# Spielserver sollen ins Internet (Updates, Workshop), aber nicht ins Heimnetz, nicht auf Unraid selbst und
# nicht ans Dashboard. Die Regeln setzt ein kurzlebiger Hilfscontainer mit den iptables von Unraid
# (nsenter in die Namensräume des Hosts), damit sie zum Firewall-Backend von Docker passen.
ISOLATE_PRIVATE = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16")


def isolation_script(subnet, gw_ip, dash_ip, on=True):
    """Shell-Skript für den Host. Eigene Ketten GS-ISOLATE (weitergeleitet, über DOCKER-USER) und
    GS-ISOLATE-IN (an Unraid selbst). Gateway und Dashboard sind ausgenommen. Mehrfach ausführbar."""
    subnet = str(ipaddress.ip_network(subnet))
    gw_ip, dash_ip = str(ipaddress.ip_address(gw_ip)), str(ipaddress.ip_address(dash_ip))
    ipt = "iptables -w"
    lines = [
        "set -u",
        # Der Hilfscontainer bringt seinen eigenen Suchpfad mit (ohne sbin). iptables liegt auf Unraid
        # in /usr/sbin, deshalb hier den Pfad des Hosts setzen.
        "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin; export PATH",
        # Alles auf einen Kanal: Bei einem Fehler liefert Docker nur die Fehlerausgabe zurück.
        "exec 1>&2",
        "command -v iptables >/dev/null 2>&1 || { echo 'iptables auf dem Host nicht gefunden'; exit 3; }",
        f"{ipt} -nL DOCKER-USER >/dev/null 2>&1 || {{ echo 'Kette DOCKER-USER fehlt:'; {ipt} -nL DOCKER-USER 2>&1 | tail -n 2; exit 4; }}",
        # alte Sprünge entfernen, dann die Ketten neu füllen oder löschen
        f"while {ipt} -D DOCKER-USER -s {subnet} -j GS-ISOLATE 2>/dev/null; do :; done",
        f"while {ipt} -D INPUT -s {subnet} -j GS-ISOLATE-IN 2>/dev/null; do :; done",
    ]
    if not on:
        lines += [f"{ipt} -F GS-ISOLATE 2>/dev/null; {ipt} -X GS-ISOLATE 2>/dev/null",
                  f"{ipt} -F GS-ISOLATE-IN 2>/dev/null; {ipt} -X GS-ISOLATE-IN 2>/dev/null",
                  "echo AUS", "exit 0"]
        return "\n".join(lines) + "\n"
    lines += ["set -e",
              f"{ipt} -N GS-ISOLATE 2>/dev/null || {ipt} -F GS-ISOLATE",
              f"{ipt} -N GS-ISOLATE-IN 2>/dev/null || {ipt} -F GS-ISOLATE-IN"]
    for chain in ("GS-ISOLATE", "GS-ISOLATE-IN"):
        lines += [f"{ipt} -A {chain} -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN",
                  f"{ipt} -A {chain} -s {gw_ip} -j RETURN",
                  f"{ipt} -A {chain} -s {dash_ip} -j RETURN",
                  # Namensauflösung: Docker fragt im Netz des Containers den DNS-Server von Unraid
                  f"{ipt} -A {chain} -p udp --dport 53 -j RETURN",
                  f"{ipt} -A {chain} -p tcp --dport 53 -j RETURN"]
    lines += [f"{ipt} -A GS-ISOLATE -d {dash_ip} -j DROP",
              f"{ipt} -A GS-ISOLATE -d {gw_ip} -j DROP",
              f"{ipt} -A GS-ISOLATE -d {subnet} -j RETURN"]
    lines += [f"{ipt} -A GS-ISOLATE -d {n} -j DROP" for n in ISOLATE_PRIVATE]
    lines += [f"{ipt} -A GS-ISOLATE -j RETURN",
              f"{ipt} -A GS-ISOLATE-IN -j DROP",
              f"{ipt} -I DOCKER-USER -s {subnet} -j GS-ISOLATE",
              f"{ipt} -I INPUT -s {subnet} -j GS-ISOLATE-IN",
              "echo AN"]
    return "\n".join(lines) + "\n"


def apply_isolation(client):
    """Regeln auf Unraid setzen (GS_ISOLATE=0 schaltet sie ab). Fehler stoppen nichts, sie stehen im Log."""
    on = os.environ.get("GS_ISOLATE", "1").strip().lower() not in ("0", "nein", "no", "false", "aus")
    me = self_container(client)
    if me is None:
        log("Heimnetz-Sperre für Spielserver: übersprungen (Steuer-Container nicht gefunden)")
        return None
    subnet, gw_ip, dash_ip = net_params()
    try:
        out = client.containers.run(
            me.image.id, entrypoint=["nsenter", "-t", "1", "-m", "-n", "--", "/bin/sh", "-c",
                                     isolation_script(subnet, gw_ip, dash_ip, on)],
            privileged=True, pid_mode="host", network_mode="host", remove=True, user="root",
            labels={"gs.role": "helper"}, stdout=True, stderr=True)
        text = out.decode(errors="replace").strip()
    except Exception as e:
        err = getattr(e, "stderr", None)
        text = (err.decode(errors="replace") if isinstance(err, bytes) else str(err or e)).strip()
        code = getattr(e, "exit_status", None)
        text = f"{text or 'keine Ausgabe'} (Exit-Code {code})" if code is not None else (text or repr(e))
    if "AN" in text.split():
        log(f"Heimnetz-Sperre für Spielserver: an (Spiele in {subnet} erreichen Heimnetz, Unraid und Dashboard nicht)")
        return True
    if "AUS" in text.split():
        log("Heimnetz-Sperre für Spielserver: aus (GS_ISOLATE=0)")
        return False
    log(f"WARNUNG: Heimnetz-Sperre für Spielserver nicht gesetzt: {text[-300:]}")
    return None


def apply_runtime(client):
    """Netz, Anbindung des Steuer-Containers und Gateway mit dem zuletzt erzeugten Stand herstellen."""
    subnet, _, dash_ip = net_params()
    net = ensure_network(client, subnet)
    connect_self(client, net, dash_ip)
    apply_isolation(client)
    if os.path.exists(os.path.join(GEN, "core.env")) and os.path.exists(os.path.join(GEN, "gateway", "forward.sh")):
        return sync_gateway(client)
    log("Gateway nicht gestartet: es gibt noch keinen gültigen Stand von games.yml")
    return False


def cmd_bootstrap(args):
    need_root()
    client = docker_client()
    version = (read_text(os.path.join(GS_HOME, "VERSION")) or "dev").strip()
    log(f"Version {version}")
    if not check_mount(client):
        sys.exit(3)
    migrate_v1(client)
    ensure_files()
    ok = True
    with lock():
        try:
            ensure_template_admin()
        except SystemExit:
            log("FEHLER: users.yml ist beschädigt, der Admin aus dem Unraid-Template wurde nicht angelegt.")
        try:
            generate()
        except SystemExit:
            ok = False
            log("FEHLER in games.yml oder users.yml (siehe oben). Es gilt der zuletzt gültige Stand. "
                "Nach dem Korrigieren: gs apply")
        apply_runtime(client)
    sys.exit(0 if ok else 1)


def cmd_sync(args):
    need_root()
    client = docker_client()
    with lock():
        _, games, users = generate()
        log(f"Generiert: {len(games)} Spiel(e), {len(users)} Benutzer")
        apply_runtime(client)
    log("Fertig. Das Dashboard übernimmt die Änderungen nach ein paar Sekunden.")


# ------------------------------------------------------------------ Spiele
def ruamel():
    from ruamel.yaml import YAML
    y = YAML()
    y.preserve_quotes = True
    y.width = 200
    y.indent(mapping=2, sequence=2, offset=0)
    return y


def edit_games_yml(fn):
    """games.yml verlustfrei ändern (Kommentare und andere Abschnitte bleiben erhalten)."""
    y = ruamel()
    with open(GAMES_YML, encoding="utf-8") as f:
        doc = y.load(f)
    fn(doc)
    import io
    buf = io.StringIO()
    y.dump(doc, buf)
    mode = os.stat(GAMES_YML).st_mode & 0o777
    write_file(GAMES_YML, buf.getvalue(), mode)


def edit_games(fn):
    """Liste der Spiele in games.yml verlustfrei ändern."""
    from ruamel.yaml.comments import CommentedSeq

    def inner(doc):
        games = doc.get("games")
        if not isinstance(games, CommentedSeq) or not games:
            new = CommentedSeq(list(games or []))
            new.fa.set_block_style()
            doc["games"] = games = new
        fn(games)
    edit_games_yml(inner)


def next_free_ip(cfg):
    net = ipaddress.ip_network(str(cfg["network"]["subnet"]))
    used = {str(cfg["gateway"]["ip"]), str(cfg["dashboard"]["ip"])} | {str(g["ip"]) for g in cfg["games"]}
    if os.path.isdir(STACKS):
        for d in os.listdir(STACKS):
            if not d.startswith("."):
                ip = read_env(os.path.join(STACKS, d, ".env")).get("GAME_IP")
                if ip:
                    used.add(ip)
    for ip in itertools.islice(net.hosts(), 9, None):
        if str(ip) not in used:
            return str(ip)
    die("Keine freie IP im Subnetz")


def random_password(n=16):
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


def no_docker():
    return os.environ.get("GS_NO_DOCKER") == "1"


def subst_ports(text, vals, where):
    def rep(m):
        if m.group(1) not in vals:
            die(f"{where}: Platzhalter {{{m.group(1)}}} ist nicht in port_vars eingetragen")
        return str(vals[m.group(1)] + int(m.group(2) or 0))
    return PLACEHOLDER_RE.sub(rep, str(text))


def template_ports(gdef, vals, where):
    ports = [subst_ports(p, vals, where) for p in gdef.get("ports") or []]
    q = copy.deepcopy(gdef.get("query") or {"type": "none"})
    if isinstance(q, dict) and "port" in q:
        try:
            q["port"] = int(subst_ports(q["port"], vals, where))
        except ValueError:
            die(f"{where}: query.port ist keine Zahl")
    return ports, q


def port_conflict(cfg, ports, skip=None):
    """Warum diese Ports nicht frei sind, oder None."""
    reserved = reserved_ports()
    ranges = public_ranges(cfg["gateway"], reserved)
    used = {}
    for g in cfg["games"]:
        if g.get("name") == skip:
            continue
        for p in g.get("ports") or []:
            lo, hi, proto = parse_port(p, f"Spiel '{g.get('name')}'")
            for x in range(lo, hi + 1):
                used[(proto, x)] = g.get("name")
    for p in ports:
        lo, hi, proto = parse_port(p, "Vorlage")
        if not in_ranges(ranges, lo, hi, proto):
            return f"{p} liegt außerhalb von gateway.public_ports"
        for x in range(lo, hi + 1):
            if (proto, x) in reserved:
                return f"Port {x}/{proto} ist reserviert"
            if (proto, x) in used:
                return f"Port {x}/{proto} benutzt schon '{used[(proto, x)]}'"
    return None


def port_vars_of(gdef, tpl_env, where):
    pv = gdef.get("port_vars") or {}
    if not isinstance(pv, dict):
        die(f"{where}: port_vars muss eine Zuordnung VARIABLE: Schrittweite sein")
    base = {}
    for var, step in pv.items():
        if not KEY_RE.fullmatch(str(var)) or isinstance(step, bool) or not isinstance(step, int) or step < 1:
            die(f"{where}: port_vars: '{var}: {step}' ist ungültig")
        if not str(tpl_env.get(var, "")).isdigit():
            die(f"{where}: {var} fehlt in der .env der Vorlage oder ist keine Zahl")
        base[var] = int(tpl_env[var])
    return pv, base


def parse_ram(value):
    """RAM-Grenze aus Dashboard oder Konsole (ganze GB, 0 = keine Grenze) als Wert für MEM_LIMIT."""
    v = str(value).strip()
    if not RAM_RE.fullmatch(v) or int(v) > RAM_MAX_GB:
        die(f"RAM-Grenze: ganze Zahl in GB von 0 bis {RAM_MAX_GB}, 0 = keine Grenze")
    return f"{int(v)}g" if int(v) else ""


def ram_text(mem):
    """MEM_LIMIT lesbar: 16g -> 16 GB, leer oder 0 -> keine Grenze, alles andere unverändert."""
    mem = str(mem or "").strip()
    m = re.fullmatch(r"(\d+)([gGmM])?[bB]?", mem)
    if not mem or (m and int(m.group(1)) == 0):
        return "keine Grenze"
    return f"{int(m.group(1))} {m.group(2).upper()}B" if m and m.group(2) else mem


def host_ram_gb():
    """Arbeitsspeicher von Unraid in GB (ein Container sieht den des Hosts), None wenn unbekannt."""
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return round(int(line.split()[1]) / 1024 / 1024)
    except (OSError, ValueError, IndexError):
        pass
    return None


def ram_note(mem):
    """Hinweis, wenn die Grenze über dem Arbeitsspeicher von Unraid liegt und damit nie greift."""
    m = re.fullmatch(r"(\d+)g", mem or "")
    total = host_ram_gb()
    if m and total and int(m.group(1)) > total:
        return f" Hinweis: Unraid hat nur etwa {total} GB, diese Grenze greift damit praktisch nie."
    return ""


def uses_mem_limit(sdir):
    """Wertet die docker-compose.yml des Servers MEM_LIMIT aus? Bei eigenen Vorlagen nicht garantiert."""
    return "MEM_LIMIT" in (read_text(os.path.join(sdir, "docker-compose.yml")) or "")


def cmd_add_game(args):
    need_root()
    name, template = args.name, args.template
    if not GAME_RE.fullmatch(name) or name in RESERVED_NAMES:
        die("Name: a-z, 0-9, - und _, höchstens 31 Zeichen, nicht gateway oder gameserver-stack")
    ram = getattr(args, "ram", None)
    mem = None if ram is None or str(ram).strip() == "" else parse_ram(ram)  # leer: Standard der Vorlage
    if not DATA_ROOT.startswith("/"):
        die(f"GAMEDATA_ROOT '{DATA_ROOT}' ist kein absoluter Pfad")
    tdir = find_template(template)
    if not tdir:
        die(f"Vorlage '{template}' nicht gefunden. Verfügbar: {', '.join(list_templates())}")
    where = f"Vorlage '{template}'"
    with lock():
        cfg = load_cfg()
        validate(cfg)
        if any(g["name"] == name for g in cfg["games"]):
            die(f"Spiel '{name}' existiert schon")
        sdir = os.path.join(STACKS, name)
        if os.path.exists(sdir):
            die(f"stacks/{name} existiert schon. Anderen Namen wählen oder den Ordner wegräumen.")
        data = os.path.join(DATA_ROOT, name)
        adopt = str(getattr(args, "adopt", "") or "") in ("1", "True", "true")
        try:
            used = os.path.isdir(data) and bool(os.listdir(data))
        except OSError:
            used = True
        if (used or os.path.isfile(data)) and not adopt:
            die(f"In {data} liegen schon Dateien, vielleicht von einem anderen Container oder einem früher "
                f"entfernten Server. Der neue Server würde sie benutzen und verändern. Anderen Namen wählen oder, "
                f"wenn genau das gewollt ist, 'Vorhandene Spieldaten übernehmen' ankreuzen (Konsole: --adopt).")
        ip = next_free_ip(cfg)
        gdef = load_yaml(os.path.join(tdir, "game.yml"))
        with open(os.path.join(tdir, ".env"), encoding="utf-8") as f:
            lines = [ln.replace("__NAME__", name).replace("__IP__", ip).replace("__DATAROOT__", DATA_ROOT) for ln in f]
        pv, base = port_vars_of(gdef, parse_env_lines(lines), where)
        first = None
        for k in range(100):
            vals = {v: base[v] + k * pv[v] for v in pv}
            ports, query = template_ports(gdef, vals, where)
            reason = port_conflict(cfg, ports)
            if not reason:
                break
            first = first or reason
            if not pv:
                break
        if reason:
            die(f"Keine freien Ports für {template}: {first}. Bei einer eigenen Vorlage ohne port_vars die Ports "
                f"anpassen, sonst gateway.public_ports erweitern.")
        title = args.title or gdef.get("title", name)
        if not args.title and any(str(g.get("title", "")).lower() == title.lower() for g in cfg["games"]):
            title = f"{title} ({name})"
        entry = {"name": name, "title": title, "template": template, "ip": ip, "ports": ports, "query": query}
        for k in TEMPLATE_GAME_KEYS:
            if k in gdef:
                entry[k] = copy.deepcopy(gdef[k])
        trial = copy.deepcopy(cfg)
        trial["games"].append(entry)
        validate(trial)  # bricht ab, bevor etwas geschrieben wurde

        generated, out = {}, []
        for line in lines:
            key = line.split("=", 1)[0].strip()
            if key in vals and "=" in line:
                line = f"{key}={vals[key]}\n"
            if "__RANDOM__" in line:
                pw = random_password()
                line = line.replace("__RANDOM__", pw)
                generated[key] = pw
            out.append(line)
        if mem is not None:
            for i, line in enumerate(out):
                if re.match(r"\s*MEM_LIMIT\s*=", line):
                    out[i] = f"MEM_LIMIT={mem}\n"
                    break
            else:
                if out and not out[-1].endswith("\n"):
                    out[-1] += "\n"
                out.append(f"MEM_LIMIT={mem}\n")
        limit = parse_env_lines(out).get("MEM_LIMIT")
        try:
            os.makedirs(sdir)
            shutil.copy(os.path.join(tdir, "docker-compose.yml"), os.path.join(sdir, "docker-compose.yml"))
            write_file(os.path.join(sdir, ".env"), "".join(out), 0o600)
            edit_games(lambda games: games.append(entry))
        except BaseException:
            shutil.rmtree(sdir, ignore_errors=True)
            raise
    print(f"Server '{name}' ({title}) aus Vorlage '{template}' angelegt, IP {ip}.")
    print(f"Ports: {', '.join(ports)}" + (" (die Standard-Ports waren schon belegt)" if first else ""))
    print(f"Spieldaten: {DATA_ROOT}/{name}" + (" (vorhandene Dateien übernommen)" if used else ""))
    if limit is not None and uses_mem_limit(sdir):
        print(f"RAM-Grenze: {ram_text(limit)}." + ram_note(limit))
    elif mem is not None:
        print("Hinweis: Diese Vorlage wertet MEM_LIMIT nicht aus, die RAM-Grenze wirkt hier nicht.")
    for k, v in generated.items():
        print(f"Zufällig erzeugt: {k}={v}")
    if not no_docker():
        print("Lade das Docker-Image vorab herunter, damit der erste Start schneller geht ...", flush=True)
        r = subprocess.run(["docker", "compose", "-f", os.path.join(sdir, "docker-compose.yml"), "pull", "--quiet"],
                           env=clean_env(), stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        if r.returncode != 0:
            print("Image konnte nicht geladen werden, das passiert dann beim ersten Start.")
    hint = gdef.get("hint")
    if getattr(args, "apply", False):
        apply_now()
        if isinstance(gdef.get("accept"), dict):
            print(f"Vor dem ersten Start: '{gdef['accept']['title']}' im Dashboard bei {title}.")
        for r in gdef.get("require") or []:
            print(f"Vor dem ersten Start fehlt noch {r['title']}. " + str(r.get("hint", "")))
        print("Fertig. Das Dashboard lädt in ein paar Sekunden neu, danach ist der Server unter Spiele zu sehen.")
    else:
        if isinstance(hint, str):
            print("Hinweis: " + hint.replace("__NAME__", name))
        print(f"Jetzt stacks/{name}/.env prüfen (z.B. mit nano) und dann: gs apply")


def apply_now():
    """Nach Änderungen aus dem Dashboard: erzeugen und Netz/Gateway anpassen (wie gs apply)."""
    if no_docker():
        with lock():
            generate()
        return
    cmd_sync(None)


def cmd_remove_game(args):
    need_root()
    name = args.name
    with lock():
        cfg = load_cfg()
        if not any(g.get("name") == name for g in cfg["games"]):
            die(f"Spiel '{name}' nicht in games.yml")
        sdir = os.path.join(STACKS, name)
        if not no_docker():
            import docker
            client = docker_client()
            try:
                c = client.containers.get(name)
                if c.status == "running":
                    die(f"{name} läuft noch. Erst stoppen: gs stop {name}")
            except docker.errors.NotFound:
                pass
            if os.path.isfile(os.path.join(sdir, "docker-compose.yml")):
                subprocess.run(["docker", "compose", "-f", os.path.join(sdir, "docker-compose.yml"), "down"],
                               env=clean_env())
        data_dir = read_env(os.path.join(sdir, ".env")).get("SERVERFILES_DIR")
        if os.path.isdir(sdir):
            os.makedirs(REMOVED, exist_ok=True)
            dest = os.path.join(REMOVED, f"{name}-{time.strftime('%Y%m%d-%H%M%S')}")
            shutil.move(sdir, dest)
        for p in (os.path.join(DASH_DIR, "entities", f"{name}.json"),):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(p)

        def drop(games):
            for i in reversed(range(len(games))):
                if games[i].get("name") == name:
                    del games[i]
        edit_games(drop)
    print(f"'{name}' entfernt. Die Stack-Dateien liegen unter stacks/.entfernt/.")
    if data_dir:
        print(f"Die Spieldaten in {data_dir} wurden nicht gelöscht.")
    if getattr(args, "apply", False):
        apply_now()
        print("Das Dashboard lädt in ein paar Sekunden neu.")
    else:
        print("Aktivieren mit: gs apply")


# ------------------------------------------------------------------ Minecraft-Whitelist
MOJANG_LOOKUP = ("https://api.mojang.com/users/profiles/minecraft/{}",
                 "https://api.minecraftservices.com/minecraft/profile/lookup/name/{}")


def mc_lookup(name):
    """Java-Profil bei Mojang suchen. (Name in richtiger Schreibweise, UUID), None wenn es ihn nicht gibt,
    RuntimeError wenn Mojang nicht erreichbar ist."""
    import urllib.error
    import urllib.request
    last = None
    for url in MOJANG_LOOKUP:
        try:
            req = urllib.request.Request(url.format(name), headers={"User-Agent": "gameserver-stack"})
            with urllib.request.urlopen(req, timeout=8) as r:
                if r.status == 204:
                    return None
                d = json.loads(r.read(65536))
            uid = str(d["id"]).replace("-", "").lower()
            canon = str(d["name"])
            if not re.fullmatch(r"[0-9a-f]{32}", uid) or not MC_NAME_RE.fullmatch(canon):
                raise ValueError("unerwartete Antwort")
            return canon, f"{uid[:8]}-{uid[8:12]}-{uid[12:16]}-{uid[16:20]}-{uid[20:]}"
        except urllib.error.HTTPError as e:
            if e.code in (204, 404):
                return None
            last = e
        except Exception as e:
            last = e
    raise RuntimeError(str(last))


def set_env_value(path, key, value):
    """Eine Zeile KEY=... in einer .env ersetzen oder anhängen, alles andere bleibt, wie es ist."""
    with open(path, encoding="utf-8") as f:
        lines = f.readlines()
    for i, line in enumerate(lines):
        if re.match(rf"\s*(export\s+)?{re.escape(key)}\s*=", line):
            lines[i] = f"{key}={value}\n"
            break
    else:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f"{key}={value}\n")
    write_file(path, "".join(lines), 0o600)


def update_server_whitelist(data_dir, change):
    """whitelist.json im Datenordner des Servers anpassen, falls es sie schon gibt.
    Der Ordner gehört dem Spielserver: keine Links folgen, nur eine normale Datei bearbeiten.
    Besitzer und Rechte der Datei bleiben erhalten."""
    path = os.path.join(data_dir, "whitelist.json")
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | getattr(os, "O_NOCTTY", 0) | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    except OSError as e:
        log(f"whitelist.json nicht bearbeitet ({e.strerror}), wird beim nächsten Start übernommen")
        return False
    with os.fdopen(fd, "r+", encoding="utf-8") as f:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 1024 * 1024:
            log("whitelist.json ist keine normale Datei, nicht bearbeitet")
            return False
        try:
            entries = json.load(f)
        except ValueError:
            entries = []
        entries = [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []
        f.seek(0)
        f.truncate()
        json.dump(change(entries), f, indent=2)
        f.write("\n")
    return True


def cmd_whitelist(args):
    need_root()
    cfg = load_cfg()
    game = next((g for g in validate(cfg) if g["name"] == args.name), None)
    if not game:
        die(f"Spiel '{args.name}' nicht gefunden")
    if game.get("whitelist") != "minecraft":
        die(f"{game['title']} hat keine Whitelist")
    env_path = os.path.join(STACKS, args.name, ".env")
    env = read_env(env_path)
    names = [x for x in re.split(r"[,\s]+", env.get("WHITELIST", "")) if x]
    if args.op == "list":
        print("Freigeschaltet: " + ", ".join(names) if names else "Noch niemand freigeschaltet.")
        return
    player = args.player or ""
    if not MC_NAME_RE.fullmatch(player):
        die("Minecraft-Namen bestehen aus 3 bis 16 Buchstaben, Ziffern oder _")
    known = {n.lower(): n for n in names}
    if args.op == "add":
        if player.lower() in known:
            print(f"{known[player.lower()]} ist schon freigeschaltet.")
            return
        try:
            found = mc_lookup(player)
        except RuntimeError as e:
            die(f"Mojang ist gerade nicht erreichbar ({e}). Bitte später nochmal versuchen.")
        if not found:
            die(f"Den Minecraft-Namen '{player}' gibt es nicht. Gemeint ist der Name aus Minecraft Java Edition.")
        player, uuid = found
        names.append(player)

        def change(entries):
            return [e for e in entries if e.get("uuid") != uuid] + [{"uuid": uuid, "name": player}]
    else:
        if player.lower() not in known:
            die(f"{player} steht nicht auf der Whitelist.")
        player = known[player.lower()]
        names = [n for n in names if n.lower() != player.lower()]

        def change(entries):
            return [e for e in entries if str(e.get("name", "")).lower() != player.lower()]
    set_env_value(env_path, "WHITELIST", ",".join(names))
    data_dir = env.get("SERVERFILES_DIR", "")
    if data_dir.startswith("/") and os.path.isdir(data_dir):
        update_server_whitelist(data_dir, change)
    done = "freigeschaltet" if args.op == "add" else "von der Whitelist entfernt"
    cont = None
    if not no_docker():
        import docker
        try:
            c = docker_client().containers.get(args.name)
            if c.status == "running" and (c.labels or {}).get("gs.game") == args.name:
                cont = c
        except docker.errors.NotFound:
            pass
    if cont is None:
        print(f"{player} ist {done}. Gilt ab dem nächsten Start.")
        return
    r = cont.exec_run(["rcon-cli", "whitelist", "reload"])
    if r.exit_code == 0:
        print(f"{player} ist {done}, sofort wirksam.")
    else:
        print(f"{player} ist {done}. Der Server lädt gerade noch, es gilt spätestens ab dem nächsten Start.")


# ------------------------------------------------------------------ Garry's Mod: Workshop und Einstellungen
# Die Sammlungen stehen in stacks/<name>/workshop.json. Vor jedem Start schreibt gs daraus und aus den
# Einstellungen Dateien nach stacks/<name>/gs-files/. Die Vorlage bindet den Ordner als /opt/custom ein,
# das ich777-Image führt /opt/custom/user.sh vor dem Serverstart aus, und das kopiert die Dateien
# in den Spielordner und lädt fehlende Addons. Nur Admins dürfen Sammlungen hinzufügen: Addons sind Lua-Code, der auf dem Server
# und bei allen Spielern läuft.
GS_FILES = "gs-files"
LUA_PREFIX = "gameserver_stack_"
MAP_NAME_RE = re.compile(r"[a-z0-9]{1,8}_[a-z0-9_]{1,55}")  # z.B. ttt_minecraft_b5, gm_construct
GS_FILES_HEADER = "Erzeugt von gameserver-stack aus dem Dashboard. Änderungen hier gehen beim nächsten Start verloren."
USER_SH = """#!/bin/bash
# """ + GS_FILES_HEADER + """
# Das ich777-Image führt diese Datei vor jedem Start als root aus. Sie übernimmt die Einstellungen und lädt per
# SteamCMD die Addons aus addons.txt, die nicht über +host_workshop_collection kommen.
src="${GS_CUSTOM:-/opt/custom}"
server="${SERVER_DIR:-/serverdata/serverfiles}"
steamcmd="${STEAMCMD_DIR:-/serverdata/steamcmd}"
dst="$server/garrysmod"
work="$server/gameserver_stack_workshop"
say() { echo "---gameserver-stack: $*---"; }

mkdir -p "$dst/addons" "$dst/lua/autorun/server" || exit 1
rm -f "$dst/lua/autorun/server/""" + LUA_PREFIX + """"*.lua
cp -f "$src/""" + LUA_PREFIX + """"*.lua "$dst/lua/autorun/server/" || exit 1
# Frühere Versionen übergaben die Addons in dieser Datei. Die eigene entfernen, sonst lädt ein
# neueres Garry's Mod die Addons doppelt.
if grep -qs '^"gameserver_stack"' "$dst/cfg/srcds_workshop_ids.txt"; then rm -f "$dst/cfg/srcds_workshop_ids.txt"; fi
say "Einstellungen übernommen"

ids=()
while read -r id; do
  [[ "$id" =~ ^[0-9]+$ ]] && ids+=("$id")
done < "$src/addons.txt"

# Addons, die nicht mehr dazugehören, aushängen
for f in "$dst/addons/""" + LUA_PREFIX + """"*; do
  [ -e "$f" ] || continue
  id="${f##*_}"; id="${id%%.*}"
  [[ " ${ids[*]} " == *" $id "* && "$f" == *.gma ]] || rm -f "$f"
done
if [ "${#ids[@]}" -eq 0 ]; then rm -rf "$work"; exit 0; fi

# Datei eines Addons im SteamCMD-Ordner: .gma, bei alten Addons eine LZMA-gepackte .bin
content() { find "$work/steamapps/workshop/content/4000/$1" -type f \\( -name '*.gma' -o -name '*.bin' \\) -size +0 2>/dev/null | head -n 1; }

# LZMA entpacken: Im Image fehlen xz und python3, dpkg-deb ist auf Debian immer da und kann das Format.
# Dafür kommt die Datei als data.tar.lzma in ein Debian-Paket (ar-Archiv, Einträge auf gerade Länge gebracht).
unpack() {
  local size rc head='%-16s%-12s%-6s%-6s%-8s%-10s`\\n'
  size="$(stat -c %s "$1")" || return 1
  {
    printf '!<arch>\\n'
    printf "$head" debian-binary 0 0 0 100644 4; printf '2.0\\n'
    printf "$head" control.tar 0 0 0 100644 1024; head -c 1024 /dev/zero  # leeres tar, neuere dpkg lehnen 0 Byte ab
    printf "$head" data.tar.lzma 0 0 0 100644 "$size"
    cat "$1"
    [ $((size % 2)) -eq 0 ] || echo
  } > "$2.deb"
  dpkg-deb --fsys-tarfile "$2.deb" > "$2"; rc=$?
  rm -f "$2.deb"
  return "$rc"
}

fetch() {
  local list
  list="$(mktemp)" || return 1
  {
    echo "@ShutdownOnFailedCommand 0"
    echo "@NoPromptForPassword 1"
    echo "force_install_dir $work"
    echo "login anonymous"
    for id in "$@"; do echo "workshop_download_item 4000 $id"; done
    echo "quit"
  } > "$list"
  HOME="${DATA_DIR:-/serverdata}" timeout 3600 "$steamcmd/steamcmd.sh" +runscript "$list" < /dev/null
  rm -f "$list"
}

if [ ! -f "$steamcmd/steamcmd.sh" ]; then
  mkdir -p "$steamcmd"
  wget -qO- https://media.steampowered.com/client/steamcmd_linux.tar.gz | tar -xz -C "$steamcmd" || say "SteamCMD ließ sich nicht laden"
fi
mkdir -p "$work" || exit 1
say "${#ids[@]} Workshop-Addons per SteamCMD laden oder aktualisieren"
todo=("${ids[@]}")
for _ in 1 2 3; do  # SteamCMD bricht einzelne Downloads gelegentlich ab
  fetch "${todo[@]}"
  missing=()
  for id in "${todo[@]}"; do [ -n "$(content "$id")" ] || missing+=("$id"); done
  todo=("${missing[@]}")
  [ "${#todo[@]}" -gt 0 ] || break
done

ok=0
for id in "${ids[@]}"; do
  f="$(content "$id")"
  gma="$dst/addons/""" + LUA_PREFIX + """$id.gma"
  if [ -z "$f" ]; then say "Addon $id ließ sich nicht laden"; continue; fi
  if [ "$(head -c 4 "$f" | tr -d '\\0')" = GMAD ]; then
    ln -f "$f" "$gma" 2>/dev/null || cp -f "$f" "$gma" || continue
  elif [ ! -s "$gma" ] || [ "$f" -nt "$gma" ]; then
    if ! unpack "$f" "$gma.neu" || [ "$(head -c 4 "$gma.neu" | tr -d '\\0')" != GMAD ]; then
      rm -f "$gma.neu"
      say "Addon $id ließ sich nicht entpacken"
      continue
    fi
    mv -f "$gma.neu" "$gma"
  fi
  ok=$((ok + 1))
done
say "$ok von ${#ids[@]} Workshop-Addons eingehängt"
"""


def clean_title(v, limit=50):
    """Titel aus dem Steam Workshop (fremder Text) für Dashboard und Konsole entschärfen."""
    t = re.sub(r"[\x00-\x1f\x7f<>&\"`$\\]+", " ", str(v or ""))
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit].strip() or "ohne Namen"


WORKSHOP_URL = "https://steamcommunity.com/sharedfiles/filedetails/?id="

# Der Server schreibt beim Laden einer Map auf, welche Maps er wirklich hat: alle, die aus dem Workshop
# und je geladenem Addon. Der Watcher holt die Datei aus dem Container (stacks/<name>/maps.json).
GMOD_MAPS_REPORT = "/serverdata/serverfiles/garrysmod/data/gameserver_stack_maps.json"
GMOD_BASE_MAPS = ("gm_construct", "gm_flatgrass")
MAP_KEEP = "-"  # Auswahl "Bitte eine Map wählen": die Einstellung bleibt, wie sie ist
GMOD_MAPS_LUA = """-- """ + GS_FILES_HEADER + """
-- Schreibt nach garrysmod/data/gameserver_stack_maps.json, welche Maps der Server wirklich hat.
local function maps_in(path)
\tlocal out = {}
\tlocal ok, files = pcall(file.Find, "maps/*.bsp", path)
\tif ok and files then
\t\tfor _, f in ipairs(files) do out[#out + 1] = string.sub(f, 1, -5) end
\tend
\treturn out
end
local function melden()
\tlocal out = { all = maps_in("GAME"), workshop = maps_in("WORKSHOP"), addons = {}, mounted = {} }
\tfor _, a in pairs(engine.GetAddons() or {}) do
\t\t-- Von user.sh geladene Addons tragen ihre ID im Dateinamen
\t\tlocal id = string.match(tostring(a.file or ""), "gameserver_stack_(%d+)%.gma$") or a.wsid
\t\tif a.mounted and id and a.title then
\t\t\tout.mounted[#out.mounted + 1] = tostring(id)
\t\t\tlocal maps = maps_in(a.title)
\t\t\tif #maps > 0 then out.addons[tostring(id)] = maps end
\t\tend
\tend
\tfile.Write("gameserver_stack_maps.json", util.TableToJSON(out))
end
-- Gleich beim Laden der Map: ein leerer Server ruht, Timer laufen dann erst mit dem ersten Spieler.
hook.Add("Initialize", "gameserver_stack_maps", function()
\tpcall(melden)
\ttimer.Simple(5, function() pcall(melden) end)
end)
"""


def map_groups(name, entries):
    """(wählbar, Gruppen, gemeldet): welche Maps der Server hat, nach Herkunft.
    Wählbar: nur Maps, die es beim nächsten Start gibt. Gruppen: [(Titel, Zustand, Maps)] mit Zustand
    spiel, an, aus oder offen (der Server ist mit dieser Sammlung noch nie gestartet). Ohne Meldung des
    Servers gelten nur die Maps, die zum Spiel gehören."""
    report = load_map_report(os.path.join(STACKS, name, "maps.json"))
    if report is None or not report["all"]:
        base = sorted(GMOD_BASE_MAPS)
        return base, [("Zum Spiel", "spiel", base)] + [
            (e["title"], "offen" if e["active"] else "aus", []) for e in entries], False
    by_addon, seen = report["addons"], set(report["mounted"]) | set(report["addons"])
    known = {m for maps in by_addon.values() for m in maps}
    from_workshop = set(report["workshop"])
    # Zum Spiel: alles, was weder aus dem Workshop kommt noch zu einem bekannten Addon gehört
    base = [m for m in report["all"] if m not in known and m not in from_workshop]
    groups, active = [("Zum Spiel", "spiel", base)], set(base)
    # Workshop-Maps, die sich keinem Addon zuordnen ließen: es gibt sie, solange eine Sammlung aktiv ist
    loose = [m for m in report["all"] if m in from_workshop and m not in known]
    if loose and any(e["active"] for e in entries):
        groups.append(("Aus aktiven Sammlungen", "an", loose))
        active.update(loose)
    for e in (x for x in entries if x["active"]):
        maps = sorted({m for i in e["items"] for m in by_addon.get(i, [])})
        loaded = any(i in seen for i in e["items"])
        groups.append((e["title"], "an" if loaded else "offen", [m for m in maps if m not in active]))
        active.update(maps)
    for e in (x for x in entries if not x["active"]):
        maps = sorted({m for i in e["items"] for m in by_addon.get(i, [])} - active)
        groups.append((e["title"], "aus", maps))
    return sorted(active), groups, True


def map_problem(g, value):
    """Warum der Server diese Map nicht laden kann, oder None. Nur Garry's Mod: dort meldet er seine Maps."""
    if g.get("workshop") != "garrysmod":
        return None
    active, groups, reported = map_groups(g["name"], load_workshop(g["name"]))
    if value in active:
        return None
    off = next((title for title, state, maps in groups if state == "aus" and value in maps), None)
    if off:
        return (f"Die Map {value} gehört zur ausgeschalteten Sammlung {off}. Ein Admin kann sie unter "
                f"Workshop-Sammlungen einschalten.")
    text = f"Die Map {value} gibt es auf dem Server nicht."
    if not reported or any(state == "offen" for _, state, _ in groups):
        text += (" Maps aus dem Workshop sind wählbar, sobald der Server einmal mit ihrer Sammlung gestartet ist, "
                 "z.B. auf gm_flatgrass.")
    return text


def map_argument(name, entries, current):
    """Map-Feld im Formular: eine Auswahlliste statt freier Eingabe. Oben die Maps, die der Server hat, ganz
    unten die aus ausgeschalteten Sammlungen (CUSTOM_JS graut sie aus). OliveTin zeigt Beschreibungen als
    HTML, Map-Namen und Titel sind auf harmlose Zeichen begrenzt (MAP_FILE_RE, clean_title)."""
    active, groups, reported = map_groups(name, entries)
    choices, seen = [{"value": m, "title": m} for m in active], set(active)
    for title, state, maps in groups:
        for m in maps if state == "aus" else []:
            if m not in seen:
                seen.add(m)
                choices.append({"value": m, "title": f"{m}{MAP_OFF_MARK}{title}"})
    notes = ["Zur Auswahl stehen die Maps, die der Server hat."]
    arg = {"choices": choices}
    if current in active:
        arg["default"] = current
    else:
        # Kein stiller Wechsel: Wer nur etwas anderes speichert, ändert die Map nicht mit
        choices.insert(0, {"value": MAP_KEEP, "title": "Bitte eine Map wählen"})
        arg["default"] = MAP_KEEP
        if MAP_FILE_RE.fullmatch(current):
            notes.append(f"<strong>Eingestellt ist {current}, diese Map hat der Server nicht.</strong>"
                         if reported else f"Eingestellt ist {current}, der Server hat diese Map noch nicht gemeldet.")
    waiting = [title for title, state, _ in groups if state == "offen"]
    if waiting:
        notes.append("Maps aus " + ", ".join(html.escape(t, quote=True) for t in waiting) +
                     " erscheinen, nachdem der Server einmal mit dieser Sammlung gestartet ist.")
    elif not reported:
        notes.append("Der Server meldet seine Maps bei jedem Start, danach ist die Liste vollständig.")
    arg["description"] = " ".join(notes)
    return arg


def workshop_label(e):
    n = len(e["items"])
    what = "Addon" if e["kind"] == "addon" else f"Sammlung, {n} {'Addon' if n == 1 else 'Addons'}"
    return f"{e['title']} ({what})"


def load_workshop(name):
    data = load_json(os.path.join(STACKS, name, "workshop.json")) or {}
    out, seen = [], set()
    for e in data.get("entries") or []:
        if not isinstance(e, dict) or not WORKSHOP_ID_RE.fullmatch(str(e.get("id", ""))) or str(e["id"]) in seen:
            continue
        seen.add(str(e["id"]))
        out.append({"id": str(e["id"]), "title": clean_title(e.get("title")),
                    "kind": "addon" if e.get("kind") == "addon" else "collection",
                    "active": e.get("active") is True,
                    "items": [str(i) for i in e.get("items") or [] if WORKSHOP_ID_RE.fullmatch(str(i))][:WORKSHOP_MAX_ITEMS],
                    "maps": [str(m) for m in e.get("maps") or [] if MAP_NAME_RE.fullmatch(str(m))][:200]})
    return out[:WORKSHOP_MAX]


def save_workshop(name, entries):
    write_file(os.path.join(STACKS, name, "workshop.json"),
               json.dumps({"entries": entries}, ensure_ascii=False, indent=1) + "\n")


def steam_post(method, params):
    import urllib.parse
    import urllib.request
    req = urllib.request.Request(f"{STEAM_API}/{method}/v1/", data=urllib.parse.urlencode(params).encode(),
                                 headers={"User-Agent": "gameserver-stack"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.loads(r.read(16 * 1024 * 1024))
    resp = d.get("response") if isinstance(d, dict) else None
    if not isinstance(resp, dict):
        raise ValueError("unerwartete Antwort")
    return resp


def steam_details(ids):
    """{ID: Angaben} aus GetPublishedFileDetails, in Paketen zu 100."""
    out = {}
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        params = {"itemcount": len(chunk), **{f"publishedfileids[{k}]": v for k, v in enumerate(chunk)}}
        for f in steam_post("GetPublishedFileDetails", params).get("publishedfiledetails") or []:
            if isinstance(f, dict) and str(f.get("publishedfileid")) in chunk:
                out[str(f["publishedfileid"])] = f
    return out


def steam_children(ids):
    """{Sammlungs-ID: [(Kind-ID, ist Sammlung)]}. IDs, die keine Sammlung sind, fehlen im Ergebnis."""
    out = {}
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        params = {"collectioncount": len(chunk), **{f"publishedfileids[{k}]": v for k, v in enumerate(chunk)}}
        for c in steam_post("GetCollectionDetails", params).get("collectiondetails") or []:
            if not isinstance(c, dict) or c.get("result") != 1 or str(c.get("publishedfileid")) not in chunk:
                continue
            out[str(c["publishedfileid"])] = [
                (str(x["publishedfileid"]), x.get("filetype") == 2) for x in c.get("children") or []
                if isinstance(x, dict) and WORKSHOP_ID_RE.fullmatch(str(x.get("publishedfileid", "")))]
    return out


def is_gmod_item(f):
    return isinstance(f, dict) and f.get("result") == 1 and str(f.get("consumer_app_id")) == str(GMOD_APP_ID) \
        and not f.get("banned")


def workshop_resolve(wid):
    """(Art, Titel, Addon-IDs, Map-Namen) einer Sammlung oder eines einzelnen Addons.
    Verschachtelte Sammlungen werden aufgelöst. LookupError: gibt es nicht oder nicht für Garry's Mod,
    RuntimeError: Steam nicht erreichbar."""
    try:
        top = steam_details([wid]).get(wid)
        if not top or top.get("result") != 1:
            raise LookupError(f"{wid} gibt es im Steam Workshop nicht, oder die Sammlung ist privat "
                              "(sie muss öffentlich oder nicht gelistet sein)")
        if not is_gmod_item(top):
            raise LookupError(f"{wid} gehört nicht zu Garry's Mod oder wurde gesperrt")
        kids = steam_children([wid])
        if wid not in kids:
            kind, items = "addon", [wid]
            details = {wid: top}
        else:
            kind, items, seen, level = "collection", [], {wid}, kids
            for _ in range(5):  # höchstens fünf Ebenen verschachtelter Sammlungen
                todo = []
                for children in level.values():
                    for kid, is_coll in children:
                        if kid not in seen:
                            seen.add(kid)
                            (todo if is_coll else items).append(kid)
                if not todo or len(items) >= WORKSHOP_MAX_ITEMS:
                    break
                level = steam_children(todo)
            items = items[:WORKSHOP_MAX_ITEMS]
            details = steam_details(items)
        ok, maps = [], set()
        for i in items:
            f = details.get(i)
            if not is_gmod_item(f):
                continue  # gelöscht, privat, gesperrt oder für ein anderes Spiel
            ok.append(i)
            tags = {str(t.get("tag", "")).lower() for t in f.get("tags") or [] if isinstance(t, dict)}
            title = str(f.get("title", "")).strip().lower()
            if "map" in tags and MAP_NAME_RE.fullmatch(title):
                maps.add(title)
        return kind, clean_title(top.get("title")), ok, sorted(maps)
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"Steam Workshop nicht erreichbar ({e})") from None


def parse_workshop_id(text):
    text = str(text or "").strip()
    m = re.search(r"[?&]id=([0-9]{1,20})(?:&|$)", text) if "id=" in text else None
    if m:
        return m.group(1)
    if re.fullmatch(r"[0-9]{1,20}", text):
        return text
    die("Das ist kein Link zum Steam Workshop. Erwartet z.B. "
        "https://steamcommunity.com/sharedfiles/filedetails/?id=123456789 oder nur die Zahl.")


# Garry's Mod nimmt beim Start genau eine Sammlung (+host_workshop_collection, verschachtelte eingeschlossen) und
# lädt sie selbst. Weitere Sammlungen und einzelne Addons holt user.sh per SteamCMD und legt sie als .gma nach
# garrysmod/addons. Eine Liste von IDs (cfg/srcds_workshop_ids.txt) liest erst eine kommende Version des Spiels.
WORKSHOP_ENV = "WORKSHOP_PARAMS"
MANUAL_COLLECTION_RE = re.compile(r"\+host_workshop_collection[\s\"']+([0-9]{1,20})")


def main_collection(env, entries):
    """(Sammlungs-ID oder "", von Hand gesetzt): die Sammlung, die der Server selbst lädt. Das ist die größte
    aktive, damit für SteamCMD wenig übrig bleibt. Steht eine in EXTRA_PARAMS, gilt diese."""
    m = MANUAL_COLLECTION_RE.search(env.get("EXTRA_PARAMS", ""))
    if m:
        return m.group(1), True
    colls = [e for e in entries if e["active"] and e["kind"] == "collection" and e["items"]]
    return (max(colls, key=lambda e: len(e["items"]))["id"] if colls else ""), False


def update_workshop_params(sdir, env, entries):
    """Startparameter für die Sammlung in die .env schreiben. Ältere docker-compose.yml bekommen die Variable."""
    main, manual = main_collection(env, entries)
    value = f"+host_workshop_collection {main}" if main and not manual else ""
    if env.get(WORKSHOP_ENV, "") != value:
        set_env_value(os.path.join(sdir, ".env"), WORKSHOP_ENV, value)
    if manual:
        log(f"Hinweis: In EXTRA_PARAMS steht +host_workshop_collection {main}. Diese Sammlung lädt der Server immer, "
            "auch wenn sie im Dashboard aus ist. Bitte dort entfernen.")
    path = os.path.join(sdir, "docker-compose.yml")
    text = read_text(path) or ""
    if WORKSHOP_ENV in text:
        return
    new = text.replace("+map ${MAP} ${EXTRA_PARAMS}", "+map ${MAP} ${" + WORKSHOP_ENV + ":-} ${EXTRA_PARAMS}")
    if new != text:
        write_file(path, new)
    elif value:
        log(f"Hinweis: Die docker-compose.yml in {sdir} übergibt {WORKSHOP_ENV} nicht, der Server lädt die Sammlung "
            f"{main} nicht. Einmal 'gs template-update {os.path.basename(sdir)}' ausführen.")


def gen_workshop_files(g, env, entries):
    """{Dateiname: Inhalt} für stacks/<name>/gs-files."""
    ids, seen = [], set()
    for e in entries:
        if e["active"]:
            for i in e["items"]:
                if i not in seen:
                    seen.add(i)
                    ids.append(i)
    if len(ids) > WORKSHOP_MAX_ITEMS:
        log(f"Mehr als {WORKSHOP_MAX_ITEMS} Addons aktiv, nur die ersten werden geladen.")
        ids = ids[:WORKSHOP_MAX_ITEMS]
    main, _ = main_collection(env, entries)
    native = {i for e in entries if e["id"] == main for i in e["items"]}
    ws = [f"-- {GS_FILES_HEADER}",
          "-- Spieler laden diese Workshop-Inhalte beim Beitreten herunter.",
          "for _, id in ipairs({" + ", ".join(f'"{i}"' for i in ids) + "}) do",
          "\tresource.AddWorkshop(id)",
          "end"]
    # Konsolenvariablen aus den Einstellungen (z.B. TTT), je Spielmodus
    groups = {}
    for s in g.get("settings") or []:
        if "convar" not in s:
            continue
        v = env.get(s["key"], "")
        if s.get("type") == "bool":
            on, off = bool_values(s)
            v = on if v in ("1", on) else off
        elif v not in dict(choice_values(s)):
            continue  # unbekannter Wert: Standard des Spiels lassen
        if VALUE_RE.fullmatch(v):
            groups.setdefault(s.get("gamemode", "*"), []).append((s["convar"], v))
    st = [f"-- {GS_FILES_HEADER}", "local werte = {"]
    for gm in sorted(groups):
        st.append(f'\t["{gm}"] = {{')
        st += [f'\t\t{{"{c}", "{v}"}},' for c, v in groups[gm]]
        st.append("\t},")
    st += ["}",
           'hook.Add("Initialize", "gameserver_stack_settings", function()',
           "\tfor _, gm in ipairs({\"*\", engine.ActiveGamemode()}) do",
           "\t\tfor _, w in ipairs(werte[gm] or {}) do",
           "\t\t\tlocal cv = GetConVar(w[1])",
           "\t\t\tif cv then cv:SetString(w[2]) end",
           "\t\tend",
           "\tend",
           "end)"]
    return {"user.sh": USER_SH, "addons.txt": "".join(f"{i}\n" for i in ids if i not in native),
            f"{LUA_PREFIX}workshop.lua": "\n".join(ws) + "\n", f"{LUA_PREFIX}settings.lua": "\n".join(st) + "\n",
            f"{LUA_PREFIX}maps.lua": GMOD_MAPS_LUA}


def prepare_game_files(g, refresh=False):
    """Garry's Mod: Dateien für den Server schreiben. refresh: aktive Sammlungen vorher bei Steam neu abfragen
    (beim Start), bei Fehlern gilt der letzte Stand."""
    if g.get("workshop") != "garrysmod":
        return
    name = g["name"]
    sdir = os.path.join(STACKS, name)
    entries = load_workshop(name)
    if refresh and any(e["active"] for e in entries):
        changed = False
        for e in entries:
            if not e["active"]:
                continue
            try:
                kind, title, items, maps = workshop_resolve(e["id"])
            except (LookupError, RuntimeError) as ex:
                log(f"Workshop: {e['title']} nicht aktualisiert, es gilt der letzte Stand ({ex})")
                continue
            if (kind, title, items, maps) != (e["kind"], e["title"], e["items"], e["maps"]):
                e.update(kind=kind, title=title, items=items, maps=maps)
                changed = True
        if changed:
            save_workshop(name, entries)
    env = read_env(os.path.join(sdir, ".env"))
    update_workshop_params(sdir, env, entries)
    for fn, content in gen_workshop_files(g, env, entries).items():
        write_file(os.path.join(sdir, GS_FILES, fn), content, 0o755 if fn.endswith(".sh") else 0o644)
    if "/opt/custom" not in (read_text(os.path.join(sdir, "docker-compose.yml")) or ""):
        log(f"Hinweis: Die docker-compose.yml von {name} ist älter und übernimmt Workshop und TTT-Einstellungen "
            f"noch nicht. Einmal 'gs template-update {name}' ausführen.")


def cmd_workshop(args):
    """Workshop-Sammlungen (Dashboard: nur Admins). Exit 3: nichts geändert, game.sh startet dann nichts neu."""
    need_root()
    with lock():
        g = find_game(validate(load_cfg()), args.name)
        if g.get("workshop") != "garrysmod":
            die(f"{g['title']} hat keine Workshop-Sammlungen")
        entries = load_workshop(args.name)
        if args.op == "list":
            if not entries:
                print("Noch keine Workshop-Sammlungen.")
            for e in entries:
                print(f"  {'an ' if e['active'] else 'aus'}  {e['id']}  {workshop_label(e)}  {WORKSHOP_URL}{e['id']}")
            return
        by_id = {e["id"]: e for e in entries}
        msgs = []
        if args.op == "add":
            wid = parse_workshop_id(args.values[0] if args.values else "")
            if wid in by_id:
                if by_id[wid]["active"]:
                    print(f"{workshop_label(by_id[wid])} ist schon da und aktiv.")
                    sys.exit(3)
                by_id[wid]["active"] = True
                msgs.append(f"{workshop_label(by_id[wid])} ist schon da, jetzt wieder aktiv.")
            else:
                if len(entries) >= WORKSHOP_MAX:
                    die(f"Höchstens {WORKSHOP_MAX} Sammlungen pro Server. Erst eine entfernen.")
                try:
                    kind, title, items, maps = workshop_resolve(wid)
                except (LookupError, RuntimeError) as e:
                    die(str(e))
                e = {"id": wid, "title": title, "kind": kind, "active": True, "items": items, "maps": maps}
                entries.append(e)
                msgs.append(f"{workshop_label(e)} hinzugefügt und aktiv.")
                msgs.append("Welche Maps darin stecken, zeigt die Map-Auswahl in den Einstellungen, sobald der "
                            "Server einmal mit der Sammlung gestartet ist.")
                if kind == "collection" and not items:
                    msgs.append("Hinweis: Die Sammlung ist leer oder enthält nichts für Garry's Mod.")
        elif args.op in ("on", "off", "remove"):
            wid = args.values[0] if args.values else ""
            if wid not in by_id:
                die(f"Keine Sammlung mit der ID {wid}. Alle anzeigen: gs workshop {args.name} list")
            e = by_id[wid]
            if args.op == "remove":
                entries.remove(e)
                msgs.append(f"{workshop_label(e)} entfernt.")
            elif e["active"] == (args.op == "on"):
                print(f"{workshop_label(e)} ist schon {'aktiv' if e['active'] else 'aus'}.")
                sys.exit(3)
            else:
                e["active"] = args.op == "on"
                msgs.append(f"{workshop_label(e)}: {'aktiv' if e['active'] else 'aus'}")
        else:  # set: Formular aus dem Dashboard, <id>=1|0 ... entfernen=<id>|-
            remove = None
            for pair in args.values:
                key, sep, value = pair.partition("=")
                if key == "entfernen" and sep:
                    if value not in ("-", "") and value not in by_id:
                        die("Diese Sammlung gibt es nicht mehr. Bitte die Seite neu laden.")
                    remove = by_id.get(value)
                elif key in by_id and value in ("1", "0", "true", "false"):
                    on = value in ("1", "true")
                    if by_id[key]["active"] != on:
                        by_id[key]["active"] = on
                        msgs.append(f"{workshop_label(by_id[key])}: {'aktiv' if on else 'aus'}")
                else:
                    die("Diese Sammlung gibt es nicht mehr. Bitte die Seite neu laden.")
            if remove is not None:
                entries.remove(remove)
                msgs.append(f"{workshop_label(remove)} entfernt.")
        if not msgs:
            print("Keine Änderung.")
            sys.exit(3)
        save_workshop(args.name, entries)
        prepare_game_files(g)
        current = read_env(os.path.join(STACKS, args.name, ".env")).get("MAP", "")
        _, groups, _ = map_groups(args.name, entries)
        off = any(state == "aus" and current in maps for _, state, maps in groups)
        if off or (args.op in ("remove", "set") and map_problem(g, current)):
            msgs.append(f"Achtung, bitte eine andere Map wählen. {map_problem(g, current)}")
    for m in msgs:
        print(m)
    active = sum(1 for e in entries if e["active"])
    print(f"Aktiv: {active} von {len(entries)} Sammlungen.")
    regenerate_quietly()


# ------------------------------------------------------------------ Einstellungen, Infos, Zugriff
def find_game(games, name):
    g = next((x for x in games if x["name"] == name), None)
    if g is None:
        have = ", ".join(x["name"] for x in games) or "noch keine"
        die(f"Spiel '{name}' nicht gefunden. Vorhandene Namen: {have}")
    return g


def check_setting(s, value):
    """(gespeicherter Wert, Anzeige) oder Abbruch. Prüft genau gegen games.yml."""
    stype = s.get("type", "choice")
    if stype == "choice":
        titles = dict(choice_values(s))
        if value not in titles:
            die(f"Ungültiger Wert für {s['title']}")
        return value, titles[value]
    if stype == "bool":
        on, off = bool_values(s)
        if value in ("1", on):
            return on, "ja"
        if value in ("0", off, ""):
            return off, "nein"
        die(f"Ungültiger Wert für {s['title']}")
    if not re.fullmatch(s["pattern"], value):
        die(f"Ungültiger Wert für {s['title']}. Erlaubt: {pattern_hint(s['pattern'])}")
    return value, (value or "(leer)")


MC_VERSION_RE = re.compile(r"[0-9]{1,3}(\.[0-9]{1,3}){1,2}")
MC_MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
MC_CACHE = os.path.join(GEN, "minecraft-versions.json")


def version_tuple(v):
    return tuple(int(x) for x in v.split(".")) if MC_VERSION_RE.fullmatch(v or "") else None


def fetch_minecraft_versions():
    import urllib.request
    req = urllib.request.Request(MC_MANIFEST, headers={"User-Agent": "gameserver-stack"})
    with urllib.request.urlopen(req, timeout=5) as r:
        d = json.loads(r.read(8 * 1024 * 1024))
    out = [v["id"] for v in d["versions"] if v.get("type") == "release" and MC_VERSION_RE.fullmatch(str(v.get("id")))]
    return out[:15]


def minecraft_versions():
    """Vorschläge für die Minecraft-Version: die neuesten Veröffentlichungen laut Mojang, höchstens einmal
    am Tag geholt. Ohne Internet bleibt die letzte Liste, eigene Eingaben gehen immer."""
    cache = {}
    with contextlib.suppress(OSError, ValueError):
        cache = json.loads(read_text(MC_CACHE) or "{}")
    cache = cache if isinstance(cache, dict) else {}
    if os.environ.get("GS_OFFLINE") != "1" and time.time() - float(cache.get("tried") or 0) > 86400:
        cache["tried"] = int(time.time())
        try:
            cache["versions"] = fetch_minecraft_versions()
        except Exception as e:
            log(f"Hinweis: Liste der Minecraft-Versionen nicht abrufbar ({e}), die bisherige bleibt.")
        with contextlib.suppress(OSError):
            write_file(MC_CACHE, json.dumps(cache) + "\n", 0o644)
    return [v for v in cache.get("versions") or [] if isinstance(v, str) and MC_VERSION_RE.fullmatch(v)]


def minecraft_world_version(env):
    """Version, mit der die aktive Welt zuletzt gespeichert wurde (aus level.dat), oder None."""
    import gzip
    data_dir, level = env.get("SERVERFILES_DIR", ""), env.get("LEVEL") or "world"
    if not data_dir.startswith("/") or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", level) or level in (".", ".."):
        return None
    try:
        with gzip.open(os.path.join(data_dir, level, "level.dat")) as f:
            raw = f.read(8 * 1024 * 1024)
    except (OSError, EOFError, ValueError):
        return None
    # NBT: Compound "Version" mit dem Text "Name", z.B. 1.21.4
    start = raw.find(b"\x0a\x00\x07Version")
    m = re.search(rb"\x08\x00\x04Name\x00([\x01-\x20])", raw[start:start + 400]) if start >= 0 else None
    if not m:
        return None
    name = raw[start + m.end():start + m.end() + m.group(1)[0]].decode("ascii", "replace")
    return name if MC_VERSION_RE.fullmatch(name) else None


def guard_versions(g, env):
    """Vor dem Speichern: Minecraft nie auf eine ältere Version stellen als die, mit der die Welt gespielt wurde."""
    for s in g.get("settings") or []:
        if s.get("version_of") != "minecraft":
            continue
        want = env.get(s["key"], "")
        if want == "LATEST":
            continue
        if not version_tuple(want):
            die(f"{s['title']}: LATEST für die neueste oder eine Nummer wie im Launcher, z.B. 1.21.4 oder 26.1")
        world = minecraft_world_version(env)
        if world and version_tuple(want) < version_tuple(world):
            die(f"Die Welt '{env.get('LEVEL') or 'world'}' wurde schon mit Minecraft {world} gespielt. Eine ältere "
                f"Version ({want}) kann sie beschädigen, deshalb nichts geändert. Für eine ältere Version unter "
                f"'Welt' eine neue Welt wählen.")


def regenerate_quietly():
    """Dashboard neu erzeugen, damit die Formulare die aktuellen Werte vorbelegen."""
    try:
        with lock():
            generate()
    except SystemExit:
        log("Hinweis: Dashboard konnte nicht neu erzeugt werden, 'gs apply' zeigt den Grund.")


def cmd_set_setting(args):
    """Einzelner Wert, z.B. aus der Konsole. Prüft den Wert genau gegen games.yml und schreibt ihn in die .env."""
    need_root()
    g = find_game(validate(load_cfg()), args.name)
    s = next((x for x in g.get("settings") or [] if x["key"] == args.key), None)
    if s is None:
        die(f"{args.key} ist für {g['title']} nicht über das Dashboard änderbar")
    value, shown = check_setting(s, args.value)
    if args.key == "MAP" and map_problem(g, value):
        die(map_problem(g, value))
    path = os.path.join(STACKS, args.name, ".env")
    guard_versions(g, dict(read_env(path), **{args.key: value}))
    set_env_value(path, args.key, value)
    prepare_game_files(g)
    print(f"{s['title']} geändert." if s.get("type") == "secret" else f"{s['title']}: {shown}")
    regenerate_quietly()


def cmd_set_settings(args):
    """Formular aus dem Dashboard (game.sh settings). Erst alles prüfen, dann schreiben.
    Exit 3: nichts geändert, game.sh startet dann nichts neu."""
    need_root()
    g = find_game(validate(load_cfg()), args.name)
    allowed = {s["key"]: s for s in g.get("settings") or []
               if args.role == "leitung" or s.get("role", "spieler") == "spieler"}
    path = os.path.join(STACKS, args.name, ".env")
    env = read_env(path)
    changes = []
    for pair in args.pairs:
        key, sep, value = pair.partition("=")
        if not sep or key not in allowed:
            die(f"{key} ist hier nicht änderbar")
        s = allowed[key]
        if s.get("type") == "secret" and value == "":
            continue  # leeres Passwortfeld: unverändert lassen
        if key == "MAP" and value == MAP_KEEP and g.get("workshop") == "garrysmod":
            continue
        value, shown = check_setting(s, value)
        if env.get(key, "") != value:
            if key == "MAP" and map_problem(g, value):
                die(map_problem(g, value))
            changes.append((s, value, shown))
    if not changes:
        print("Keine Änderung.")
        sys.exit(3)
    guard_versions(g, dict(env, **{s["key"]: value for s, value, _ in changes}))
    for s, value, _ in changes:
        set_env_value(path, s["key"], value)
    prepare_game_files(g)
    for s, value, shown in changes:
        print(f"{s['title']} geändert." if s.get("type") == "secret" else f"{s['title']}: {shown}")
    regenerate_quietly()


def cmd_set_ram(args):
    """RAM-Grenze eines Servers ändern (Dashboard und gs ram über game.sh ram, nur Admins).
    Exit 3: unverändert, game.sh startet dann nichts neu."""
    need_root()
    if str(args.gb).strip() == "":
        die("RAM-Grenze fehlt: ganze Zahl in GB, 0 = keine Grenze")
    mem = parse_ram(args.gb)
    with lock():
        g = find_game(validate(load_cfg()), args.name)
        sdir = os.path.join(STACKS, args.name)
        path = os.path.join(sdir, ".env")
        if not os.path.isfile(path):
            die(f"stacks/{args.name}/.env fehlt")
        if not uses_mem_limit(sdir):
            die(f"Die docker-compose.yml von {g['title']} wertet MEM_LIMIT nicht aus, eine RAM-Grenze wirkt dort nicht.")
        old = read_env(path).get("MEM_LIMIT", "")
        if ram_text(old) == ram_text(mem):
            print(f"RAM-Grenze von {g['title']} ist schon {ram_text(mem)}.")
            sys.exit(3)
        set_env_value(path, "MEM_LIMIT", mem)
    print(f"RAM-Grenze von {g['title']}: {ram_text(mem)} (vorher {ram_text(old)})." + ram_note(mem))
    regenerate_quietly()


def cmd_precheck(args):
    """Vor dem Start: Lizenz akzeptiert, Pflichtwerte gesetzt."""
    need_root()
    g = find_game(validate(load_cfg()), args.name)
    env = read_env(os.path.join(STACKS, args.name, ".env"))
    acc = g.get("accept")
    if acc and str(env.get(acc["key"], "")).upper() != "TRUE":
        url = f" ({acc['url']})" if acc.get("url") else ""
        die(f"Der Server startet erst, wenn '{acc['title']}' erledigt ist: im Dashboard bei {g['title']} "
            f"oder in stacks/{args.name}/.env {acc['key']}=TRUE setzen{url}.")
    for r in g.get("require") or []:
        if not env.get(r["key"], ""):
            die(f"Der Server startet erst, wenn {r['title']} eingetragen ist. " + str(r.get("hint", "")))
    prepare_game_files(g, refresh=True)


def render_info(text, env, cfg):
    host = cfg["gateway"].get("public_host") or "<VPS-Adresse>"

    def rep(m):
        if m.group(1) == "HOST":
            return host
        v = env.get(m.group(1), "")
        return str(int(v) + int(m.group(2))) if m.group(2) and v.isdigit() else v
    return PLACEHOLDER_RE.sub(rep, text)


def cmd_info(args):
    need_root()
    cfg = load_cfg()
    g = find_game(validate(cfg), args.name)
    env = read_env(os.path.join(STACKS, args.name, ".env"))
    print(g["title"])
    for it in g.get("info") or []:
        if args.role == "spieler" and it.get("role", "spieler") != "spieler":
            continue
        val = env.get(it["key"], "") if "key" in it else render_info(it["value"], env, cfg)
        print(f"  {it['title']}: {val or '(keins)'}")
    if args.role == "leitung":
        for s in g.get("settings") or []:
            if s.get("type") != "secret":
                print(f"  {s['title']}: {env.get(s['key'], '') or '(leer)'}")
        if g.get("workshop") == "garrysmod":
            ws = load_workshop(args.name)
            print("  Workshop: " + ("; ".join(f"{workshop_label(e)} {'an' if e['active'] else 'aus'}" for e in ws)
                                    or "keine Sammlungen"))
    if not cfg["gateway"].get("public_host"):
        print("Hinweis für Admins: gateway.public_host in games.yml setzen, dann steht hier die echte Adresse.")


def cmd_accept(args):
    need_root()
    g = find_game(validate(load_cfg()), args.name)
    acc = g.get("accept")
    if not acc:
        die(f"{g['title']} braucht keine Zustimmung")
    set_env_value(os.path.join(STACKS, args.name, ".env"), acc["key"], "TRUE")
    print(f"{acc['title']}: erledigt. {g['title']} kann jetzt gestartet werden.")
    if acc.get("url"):
        print(f"Zum Nachlesen: {acc['url']}")


def cmd_set_access(args):
    need_root()
    if args.role not in ACCESS_ROLES:
        die("Rolle muss spieler, leitung oder aus sein")
    with lock():
        cfg = load_cfg()
        g = find_game(validate(cfg), args.game)
        user = next((u for u in load_users() if u["username"] == args.user), None)
        if user is None:
            die(f"Benutzer {args.user} nicht gefunden")
        if user["group"] == "admins":
            die(f"{args.user} ist Admin und sieht und leitet ohnehin alle Spiele")

        def change(games):
            for x in games:
                if x.get("name") != args.game:
                    continue
                for key, role in (("leaders", "leitung"), ("hidden_for", "aus")):
                    rest = [u for u in (x.get(key) or []) if u != args.user]
                    if args.role == role:
                        rest.append(args.user)
                    if rest:
                        x[key] = rest
                    elif key in x:
                        del x[key]
        edit_games(change)
        generate()
    print(f"{args.user} bei {g['title']}: {ACCESS_ROLES[args.role]}. Das Dashboard übernimmt das in ein paar Sekunden.")


def cmd_show_access(args):
    need_root()
    games, users = validate(load_cfg()), load_users()
    players = [u["username"] for u in users if u["group"] == "players"]
    admins = [u["username"] for u in users if u["group"] == "admins"]
    print("Admins (sehen und leiten alles): " + (", ".join(admins) or "-"))
    for g in games:
        lead = [u for u in g.get("leaders") or [] if u in players]
        hidden = [u for u in g.get("hidden_for") or [] if u in players and u not in lead]
        print(f"\n{g['title']} ({g['name']})")
        print("  Spielleitung: " + (", ".join(lead) or "-"))
        print("  Sieht das Spiel nicht: " + (", ".join(hidden) or "-"))
        print("  Spielt mit: " + (", ".join(u for u in players if u not in lead and u not in hidden) or "-"))


def cmd_dash_add_user(args):
    """Dashboard: Benutzer anlegen. Passwörter kommen als Umgebungsvariablen (Argumenttyp password)."""
    need_root()
    check_user_args(args.name, args.group)
    pw, pw2 = os.environ.get("PASSWORT", ""), os.environ.get("WIEDERHOLEN", "")
    if pw != pw2:
        die("Die beiden Passwörter stimmen nicht überein. Nichts geändert.")
    if any(u["username"] == args.name for u in load_users()):
        die(f"{args.name} gibt es schon. Ein neues Passwort setzt der Benutzer selbst unter Konto.")
    args.hash = hash_password(pw)
    cmd_set_user(args)


def cmd_dash_del_user(args):
    need_root()
    users = load_users()
    if args.name == os.environ.get("OT_USERNAME"):
        die("Du kannst dich nicht selbst löschen.")
    target = next((u for u in users if u["username"] == args.name), None)
    if target and target["group"] == "admins" and sum(u["group"] == "admins" for u in users) <= 1:
        die("Der letzte Admin kann nicht gelöscht werden.")
    cmd_del_user(args)


def cmd_dash_remove_game(args):
    if args.confirm != args.name:
        die("Zur Sicherheit muss der Name genau so eingetippt werden, wie er in der Auswahl steht.")
    args.apply = True
    cmd_remove_game(args)


def cmd_template_update(args):
    """Stack auf den aktuellen Stand seiner Vorlage bringen. Vorhandene Werte bleiben, neue kommen dazu."""
    need_root()
    with lock():
        cfg = load_cfg()
        g = find_game(validate(cfg), args.name)
        tdir = find_template(g.get("template") or "")
        if not tdir:
            die(f"Vorlage '{g.get('template')}' von {args.name} nicht gefunden")
        where = f"Vorlage '{g['template']}'"
        gdef = load_yaml(os.path.join(tdir, "game.yml"))
        sdir = os.path.join(STACKS, args.name)
        env_path = os.path.join(sdir, ".env")
        env = read_env(env_path)
        with open(os.path.join(tdir, ".env"), encoding="utf-8") as f:
            tpl_lines = [ln.replace("__NAME__", args.name).replace("__IP__", str(g["ip"]))
                         .replace("__DATAROOT__", DATA_ROOT) for ln in f]
        tpl_env = parse_env_lines(tpl_lines)
        pv, _ = port_vars_of(gdef, tpl_env, where)
        # Werte, die früher in GAME_PARAMS standen und jetzt eigene Variablen haben
        updates, managed = {}, gdef.get("managed_params") or {}
        if managed and env.get("GAME_PARAMS"):
            keep = []
            for piece in re.findall(r"\?[^?]*", env["GAME_PARAMS"]):
                m = re.fullmatch(r"\?([A-Za-z]+)=([A-Za-z0-9_.:-]*)", piece)
                if m and m.group(1) in managed:
                    updates[managed[m.group(1)]] = m.group(2)
                else:
                    keep.append(piece)
            updates["GAME_PARAMS"] = "".join(keep)
        # Ja/Nein-Werte auf die Schreibweise der Vorlage bringen (true -> True)
        for st in gdef.get("settings") or []:
            if isinstance(st, dict) and st.get("type") == "bool" and st.get("key") in updates:
                on, off = bool_values(st)
                v = updates[st["key"]].lower()
                updates[st["key"]] = on if v in ("true", "1", on.lower()) else off
        merged = dict(tpl_env)
        merged.update(env)
        merged.update(updates)
        vals = {v: int(merged[v]) for v in pv if str(merged.get(v, "")).isdigit()}
        if set(vals) != set(pv):
            die(f"Port-Variablen fehlen oder sind keine Zahl: {', '.join(set(pv) - set(vals))}")
        ports, query = template_ports(gdef, vals, where)
        new = {k: v for k, v in g.items() if k not in TEMPLATE_GAME_KEYS}
        new.update({"ports": ports, "query": query})
        for k in TEMPLATE_GAME_KEYS:
            if k in gdef:
                new[k] = copy.deepcopy(gdef[k])
        if "idle_minutes" in g:
            new["idle_minutes"] = g["idle_minutes"]
        reason = port_conflict(cfg, ports, skip=args.name)
        if reason:
            die(f"Ports passen nicht: {reason}")
        trial = copy.deepcopy(cfg)
        trial["games"] = [new if x["name"] == args.name else x for x in trial["games"]]
        validate(trial)

        base = backup = os.path.join(sdir, f".vorher-{time.strftime('%Y%m%d-%H%M%S')}")
        n = 1
        while os.path.exists(backup):   # zweimal in derselben Sekunde
            n += 1
            backup = f"{base}-{n}"
        os.makedirs(backup)
        for fn in ("docker-compose.yml", ".env"):
            if os.path.exists(os.path.join(sdir, fn)):
                shutil.copy2(os.path.join(sdir, fn), os.path.join(backup, fn))
        added = []
        with open(env_path, "a", encoding="utf-8") as f:
            for line in tpl_lines:
                key = line.split("=", 1)[0].strip()
                if "=" in line and not line.lstrip().startswith("#") and key not in env and key not in updates:
                    if "__RANDOM__" in line:
                        line = line.replace("__RANDOM__", random_password())
                    if not added:
                        f.write("\n# ergänzt durch gs template-update\n")
                    f.write(line if line.endswith("\n") else line + "\n")
                    added.append(key)
        for k, v in updates.items():
            set_env_value(env_path, k, v)
        os.chmod(env_path, 0o600)
        shutil.copy(os.path.join(tdir, "docker-compose.yml"), os.path.join(sdir, "docker-compose.yml"))

        def change(games):
            for x in games:
                if x.get("name") == args.name:
                    for k in list(x.keys()):
                        if k not in new:
                            del x[k]
                    for k, v in new.items():
                        x[k] = v
        edit_games(change)
    print(f"{args.name} auf den Stand der Vorlage '{g['template']}' gebracht. Sicherung: {os.path.relpath(backup, ROOT)}")
    if updates:
        print("Aus GAME_PARAMS übernommen: " + ", ".join(f"{k}={v}" for k, v in updates.items() if k != "GAME_PARAMS"))
    if added:
        print("Neu in der .env: " + ", ".join(added))
    if getattr(args, "apply", False):
        apply_now()
        print("Fertig. Das Dashboard lädt in ein paar Sekunden neu und zeigt dann die neuen Einstellungen. "
              "Läuft der Server, wirkt die neue Konfiguration nach Stop und Start.")
    else:
        print("Aktivieren mit: gs apply. Läuft der Server, wirkt die neue Konfiguration nach Stop und Start.")


def list_templates():
    names = set()
    for d in template_dirs():
        if os.path.isdir(d):
            names |= {n for n in os.listdir(d) if find_template(n)}
    return sorted(names)


def cmd_templates(args):
    for t in list_templates():
        g = load_yaml(os.path.join(find_template(t), "game.yml"))
        print(f"{t:12} {g.get('title', t)}  ports={','.join(map(str, g.get('ports', [])))}")


def cmd_list(args):
    need_root()
    for g in load_cfg()["games"]:
        print(f"{g.get('name', '?'):12} {g.get('ip', '?'):14} {g.get('title', '?')}  "
              f"ports={','.join(map(str, g.get('ports') or []))}")


# ------------------------------------------------------------------ Benutzer
def password_hasher():
    from argon2 import PasswordHasher
    return PasswordHasher(time_cost=4, memory_cost=65536, parallelism=6, hash_len=32, salt_len=16)


def hash_password(pw):
    if len(pw) < MIN_PASSWORD:
        die(f"Passwort zu kurz (mindestens {MIN_PASSWORD} Zeichen)")
    if len(pw) > 256:
        die("Passwort zu lang")
    return password_hasher().hash(pw)


def ensure_template_admin():
    """Admin aus dem Unraid-Template (GS_ADMIN_USER, GS_ADMIN_PASSWORD) anlegen oder sein Passwort setzen,
    wenn sich die Werte im Template geändert haben oder es gar keinen Admin gibt. Ein im Dashboard
    geändertes Passwort bleibt, solange das Template gleich bleibt. Aufrufer hält lock()."""
    name = (os.environ.get("GS_ADMIN_USER") or "").strip()
    pw = os.environ.get("GS_ADMIN_PASSWORD") or ""
    if not name and not pw:
        return
    if not USER_RE.fullmatch(name):
        log(f"FEHLER: Admin-Name '{name}' im Unraid-Template ist ungültig (Buchstaben, Ziffern, Punkt, - und _, "
            f"höchstens 32 Zeichen). Kein Admin angelegt.")
        return
    if not MIN_PASSWORD <= len(pw) <= 256:
        log(f"FEHLER: Das Admin-Passwort im Unraid-Template ist zu kurz (mindestens {MIN_PASSWORD} Zeichen). "
            f"Kein Admin angelegt.")
        return
    from argon2.exceptions import Argon2Error
    ph = password_hasher()
    secret = f"{name}\0{pw}"
    unchanged = False
    stamp = (read_text(ADMIN_STAMP) or "").strip()
    if stamp:
        with contextlib.suppress(Argon2Error):
            unchanged = ph.verify(stamp, secret)
    users = load_users()
    if unchanged and any(u["group"] == "admins" for u in users):
        return
    me = next((u for u in users if u["username"].lower() == name.lower()), None)
    if me and me["username"] != name:
        log(f"FEHLER: Es gibt schon den Benutzer '{me['username']}'. Den Admin-Namen im Unraid-Template genauso "
            f"schreiben. Kein Admin angelegt.")
        return
    if me:
        me["hash"], me["group"] = ph.hash(pw), "admins"
    else:
        users.append({"username": name, "group": "admins", "hash": ph.hash(pw)})
    save_users(users)
    write_file(ADMIN_STAMP, ph.hash(secret) + "\n", 0o600)
    if me:
        purge_sessions({name})
        log(f"Admin {name}: Passwort aus dem Unraid-Template gesetzt")
    else:
        log(f"Admin {name} aus dem Unraid-Template angelegt")


def cmd_hash(args):
    print(hash_password(sys.stdin.read().rstrip("\n")))


def check_user_args(name, group=None):
    if not USER_RE.fullmatch(name or ""):
        die("Benutzername: Buchstaben, Ziffern, Punkt, - und _, höchstens 32 Zeichen, "
            "am Anfang ein Buchstabe oder eine Ziffer")
    if group is not None and group not in GROUPS:
        die("Gruppe muss players oder admins sein")


def cmd_check_user(args):
    check_user_args(args.name, args.group)


def save_users(users):
    write_file(USERS_YML, yaml.safe_dump({"users": users}, allow_unicode=True, sort_keys=False), 0o600)


def activate_users(revoke=()):
    """Benutzeränderungen sofort ins Dashboard übernehmen und alte Sitzungen beenden."""
    try:
        generate()
    except SystemExit:
        log("Benutzer gespeichert, aber games.yml hat Fehler (siehe oben). Aktiv erst nach: gs apply")
        return False
    if revoke:
        request_dashboard_restart(revoke)
    return True


def cmd_set_user(args):
    need_root()
    check_user_args(args.name, args.group)
    if not args.hash.startswith("$argon2"):
        die("Ungültiger Passwort-Hash")
    with lock():
        users = load_users()
        for u in users:
            if u["username"].lower() == args.name.lower() and u["username"] != args.name:
                die(f"Es gibt schon den Benutzer '{u['username']}'. Groß- und Kleinschreibung muss gleich sein.")
        existed = any(u["username"] == args.name for u in users)
        users = [u for u in users if u["username"] != args.name]
        users.append({"username": args.name, "group": args.group, "hash": args.hash})
        save_users(users)
        active = activate_users(revoke=[args.name] if existed else [])
    state = "geändert" if existed else "angelegt"
    print(f"Benutzer {args.name} ({args.group}) {state}." + (" Das Dashboard übernimmt das in ein paar Sekunden."
                                                             if active else ""))


def cmd_del_user(args):
    need_root()
    with lock():
        users = load_users()
        rest = [u for u in users if u["username"] != args.name]
        if len(rest) == len(users):
            die(f"Benutzer {args.name} nicht gefunden")
        save_users(rest)
        cfg = load_cfg()
        if any(args.name in (g.get(key) or []) for g in cfg["games"] for key in ("leaders", "hidden_for")):
            # Sonst bekäme ein später neu angelegter Benutzer mit demselben Namen die alten Rechte
            def forget(games):
                for x in games:
                    for key in ("leaders", "hidden_for"):
                        if args.name in (x.get(key) or []):
                            rest_users = [u for u in x[key] if u != args.name]
                            if rest_users:
                                x[key] = rest_users
                            else:
                                del x[key]
            edit_games(forget)
        activate_users(revoke=[args.name])
    print(f"Benutzer {args.name} entfernt und abgemeldet.")


def cmd_list_users(args):
    need_root()
    users = load_users()
    if not users:
        print("Noch keine Benutzer. Anlegen mit: gs user add <name> admins")
    for u in users:
        print(f"{u['username']:24} {u['group']}")


def cmd_self_passwd(args):
    """Vom Dashboard-Knopf 'Passwort ändern' aufgerufen. Passwörter kommen als Umgebungsvariablen."""
    need_root()
    name = os.environ.get("OT_USERNAME", "")
    pw, pw2 = os.environ.get("NEUES_PASSWORT", ""), os.environ.get("WIEDERHOLEN", "")
    if pw != pw2:
        die("Die beiden Passwörter stimmen nicht überein. Nichts geändert.")
    new_hash = hash_password(pw)
    with lock():
        users = load_users()
        me = next((u for u in users if u["username"] == name), None)
        if me is None:
            die("Nur angemeldete Dashboard-Benutzer können ihr Passwort ändern.")
        me["hash"] = new_hash
        save_users(users)
        if not activate_users(revoke=[name]):
            die("Das Passwort ist gespeichert, wird aber erst aktiv, wenn der Admin die Konfiguration repariert.")
    print("Passwort geändert. In ein paar Sekunden wirst du abgemeldet und meldest dich mit dem neuen Passwort an.")


def cmd_purge_sessions(args):
    """Vom Entrypoint aufgerufen, während OliveTin gestoppt ist: Sitzungen widerrufener Benutzer löschen."""
    data = {}
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(read_text(RESTART_FLAG) or "{}")
    purge_sessions(set(data.get("revoke") or []))
    with contextlib.suppress(FileNotFoundError):
        os.unlink(RESTART_FLAG)


SESSION_DAYS = 30
OLIVETIN_SESSION_SECONDS = 31556952  # OliveTin stellt Sitzungen fest für ein Jahr aus


def purge_sessions(revoke, now=None):
    """Sitzungen dieser Benutzer aus sessions.yaml löschen und alle übrigen auf SESSION_DAYS begrenzen.
    Nur aufrufen, während OliveTin nicht läuft (es liest die Datei nur beim Start)."""
    path = os.path.join(DASH_DIR, "sessions.yaml")
    if not os.path.exists(path):
        return
    now = int(now or time.time())
    limit = SESSION_DAYS * 86400
    try:
        s = yaml.safe_load(read_text(path)) or {}
        n = old = 0
        for prov in (s.get("providers") or {}).values():
            sessions = (prov or {}).get("sessions") or {}
            for sid, v in list(sessions.items()):
                v = v if isinstance(v, dict) else {}
                exp = v.get("expiry")
                exp = exp if isinstance(exp, int) else 0
                if v.get("username") in revoke:
                    del sessions[sid]
                    n += 1
                    continue
                if exp > now + limit:  # noch die Jahresfrist von OliveTin: auf Anmeldung + 30 Tage kürzen
                    exp = v["expiry"] = exp - OLIVETIN_SESSION_SECONDS + limit
                if exp < now:
                    del sessions[sid]
                    old += 1
        write_file(path, yaml.safe_dump(s, sort_keys=False), 0o600)
        if n:
            log(f"{n} Sitzung(en) von {', '.join(sorted(revoke))} beendet")
        if old:
            log(f"{old} Anmeldung(en) älter als {SESSION_DAYS} Tage beendet")
    except Exception as e:
        log(f"sessions.yaml konnte nicht bereinigt werden: {e}")


def main():
    ap = argparse.ArgumentParser(prog="gs.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("bootstrap", cmd_bootstrap), ("sync", cmd_sync), ("generate", cmd_generate),
                     ("list", cmd_list), ("templates", cmd_templates), ("vps-rules", cmd_vps_rules),
                     ("hash", cmd_hash), ("list-users", cmd_list_users), ("self-passwd", cmd_self_passwd),
                     ("disconnect-self", cmd_disconnect_self), ("purge-sessions", cmd_purge_sessions)):
        sub.add_parser(name).set_defaults(fn=fn)
    a = sub.add_parser("add-game")
    a.add_argument("name")
    a.add_argument("template")
    a.add_argument("--title")
    a.add_argument("--ram", help=f"RAM-Grenze in GB, 0 = keine Grenze (Standard der Vorlagen: {RAM_DEFAULT_GB})")
    a.add_argument("--apply", action="store_true", help="danach sofort wie gs apply aktivieren")
    a.add_argument("--adopt", action="store_true", help="vorhandene Dateien im Datenordner übernehmen")
    a.set_defaults(fn=cmd_add_game)
    a = sub.add_parser("dash-add-game")
    a.add_argument("template")
    a.add_argument("name")
    a.add_argument("ram", nargs="?", default="")
    a.add_argument("adopt", nargs="?", default="0")
    a.set_defaults(fn=cmd_add_game, apply=True, title=None)
    a = sub.add_parser("set-ram")
    a.add_argument("name")
    a.add_argument("gb")
    a.set_defaults(fn=cmd_set_ram)
    r = sub.add_parser("remove-game")
    r.add_argument("name")
    r.add_argument("--apply", action="store_true")
    r.set_defaults(fn=cmd_remove_game)
    r = sub.add_parser("dash-remove-game")
    r.add_argument("name")
    r.add_argument("confirm")
    r.set_defaults(fn=cmd_dash_remove_game)
    for cmd, fn in (("template-update", cmd_template_update), ("accept", cmd_accept)):
        x = sub.add_parser(cmd)
        x.add_argument("name")
        x.set_defaults(fn=fn)
    x = sub.add_parser("dash-template-update")
    x.add_argument("name")
    x.set_defaults(fn=cmd_template_update, apply=True)
    x = sub.add_parser("set-setting")
    x.add_argument("name")
    x.add_argument("key")
    x.add_argument("value")
    x.set_defaults(fn=cmd_set_setting)
    x = sub.add_parser("set-settings")
    x.add_argument("name")
    x.add_argument("role", choices=ROLES)
    x.add_argument("pairs", nargs="*")
    x.set_defaults(fn=cmd_set_settings)
    x = sub.add_parser("vps-setup")
    x.add_argument("ip")
    x.add_argument("port")
    x.add_argument("mode", choices=list(vps.DASHBOARD_MODES))
    x.add_argument("domain", nargs="?", default="")
    x.add_argument("renew", nargs="?", default="0")
    x.set_defaults(fn=cmd_vps_setup)
    x = sub.add_parser("vps-command")
    x.add_argument("--script", action="store_true", help="das Skript selbst statt des Befehls ausgeben")
    x.set_defaults(fn=cmd_vps_command)
    sub.add_parser("vps-check").set_defaults(fn=cmd_vps_check)
    x = sub.add_parser("precheck")
    x.add_argument("name")
    x.set_defaults(fn=cmd_precheck)
    x = sub.add_parser("info")
    x.add_argument("name")
    x.add_argument("role", choices=ROLES)
    x.set_defaults(fn=cmd_info)
    x = sub.add_parser("set-access")
    x.add_argument("game")
    x.add_argument("user")
    x.add_argument("role")
    x.set_defaults(fn=cmd_set_access)
    sub.add_parser("show-access").set_defaults(fn=cmd_show_access)
    x = sub.add_parser("dash-add-user")
    x.add_argument("name")
    x.add_argument("group")
    x.set_defaults(fn=cmd_dash_add_user)
    x = sub.add_parser("dash-del-user")
    x.add_argument("name")
    x.set_defaults(fn=cmd_dash_del_user)
    s = sub.add_parser("set-user")
    s.add_argument("name")
    s.add_argument("group")
    s.add_argument("hash")
    s.set_defaults(fn=cmd_set_user)
    c = sub.add_parser("check-user")
    c.add_argument("name")
    c.add_argument("group", nargs="?")
    c.set_defaults(fn=cmd_check_user)
    w = sub.add_parser("whitelist")
    w.add_argument("name")
    w.add_argument("op", choices=("add", "remove", "list"))
    w.add_argument("player", nargs="?")
    w.set_defaults(fn=cmd_whitelist)
    w = sub.add_parser("workshop", help="Workshop-Sammlungen (Garry's Mod)")
    w.add_argument("name")
    w.add_argument("op", choices=("list", "add", "on", "off", "remove", "set"))
    w.add_argument("values", nargs="*")
    w.set_defaults(fn=cmd_workshop)
    d = sub.add_parser("del-user")
    d.add_argument("name")
    d.set_defaults(fn=cmd_del_user)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()

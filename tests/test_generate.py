#!/usr/bin/env python3
"""Tests ohne Docker. Aufruf: python tests/test_generate.py"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

import yaml

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(REPO, "app", "gs.py")
GAME_SH = os.path.join(REPO, "bin", "game.sh")
HASH = "$argon2id$v=19$m=65536,t=4,p=6$abc$def"


def run(env, *args, ok=True, stdin=None):
    p = subprocess.run([sys.executable, APP, *args], env=env, capture_output=True, text=True, input=stdin)
    if ok and p.returncode != 0:
        raise AssertionError(f"{args} schlug fehl:\n{p.stdout}\n{p.stderr}")
    if not ok and p.returncode == 0:
        raise AssertionError(f"{args} hätte fehlschlagen sollen:\n{p.stdout}")
    return p


def read(*parts):
    with open(os.path.join(*parts), encoding="utf-8") as f:
        return f.read()


def load(*parts):
    return yaml.safe_load(read(*parts))


def dump(data, *parts):
    with open(os.path.join(*parts), "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=False)


def expect_invalid(env, root, mutate, needle):
    """games.yml verändern, generate muss mit needle in der Meldung scheitern; danach zurücksetzen."""
    orig = read(root, "games.yml")
    g = load(root, "games.yml")
    mutate(g)
    dump(g, root, "games.yml")
    p = run(env, "generate", ok=False)
    assert needle in p.stderr, f"erwartet '{needle}', bekommen: {p.stderr}"
    with open(os.path.join(root, "games.yml"), "w", encoding="utf-8") as f:
        f.write(orig)


def test_generator(root, env):
    shutil.copy(os.path.join(REPO, "games.example.yml"), os.path.join(root, "games.yml"))
    with open(os.path.join(root, "games.yml"), "a", encoding="utf-8") as f:
        f.write("# Kommentar am Ende bleibt erhalten\n")
    for name, tpl in (("ark", "arkse"), ("gmod", "garrysmod"), ("forest", "theforest"), ("asa", "asa")):
        p = run(env, "add-game", name, tpl)
        if name == "ark":
            assert "Zufällig erzeugt: SRV_ADMIN_PWD=" in p.stdout, p.stdout
    # Zweiter ARK bekommt automatisch freie Ports
    p = run(env, "add-game", "ark2", "arkse")
    assert "7779-7780/udp, 27016/udp" in p.stdout, p.stdout
    e2 = read(root, "stacks", "ark2", ".env")
    assert "GAME_PORT=7779\n" in e2 and "QUERY_PORT=27016\n" in e2, e2
    g2 = [g for g in load(root, "games.yml")["games"] if g["name"] == "ark2"][0]
    assert g2["ports"] == ["7779-7780/udp", "27016/udp"] and g2["query"] == {"type": "a2s", "port": 27016}, g2
    run(env, "remove-game", "ark2")
    # Eigene Vorlage ohne port_vars: Kollision und Ports außerhalb der Bereiche, nichts bleibt liegen
    for tname, port, needle in (("fest", "7777-7778/udp", "benutzt schon 'ark'"), ("weit", "40000/udp", "außerhalb")):
        tdir = os.path.join(root, "custom-templates", tname)
        os.makedirs(tdir)
        with open(os.path.join(tdir, "game.yml"), "w") as f:
            f.write(f"title: Test {tname}\nports: [{port}]\n")
        with open(os.path.join(tdir, ".env"), "w") as f:
            f.write("STACK_NAME=__NAME__\nGAME_IP=__IP__\n")
        with open(os.path.join(tdir, "docker-compose.yml"), "w") as f:
            f.write("services: {}\n")
        p = run(env, "add-game", tname, tname, ok=False)
        assert needle in p.stderr, p.stderr
        assert not os.path.exists(os.path.join(root, "stacks", tname)), "halbfertiger Stack blieb liegen"
        shutil.rmtree(tdir)
    run(env, "add-game", "ark", "arkse", ok=False)
    run(env, "add-game", "x", "gibtsnicht", ok=False)
    run(env, "add-game", "Gross", "arkse", ok=False)
    run(env, "add-game", "gateway", "arkse", ok=False)
    run(env, "add-game", "../x", "arkse", ok=False)

    gy = read(root, "games.yml")
    assert "# Kommentar am Ende bleibt erhalten" in gy and "default_idle_minutes: 15" in gy, gy
    assert "# Abfrage-Intervall" in gy, "Kommentare in games.yml müssen erhalten bleiben"

    envark = read(root, "stacks", "ark", ".env")
    assert "SERVERFILES_DIR=/mnt/cache/appdata/ark" in envark and "GAME_IP=172.30.0.10" in envark, envark
    assert "changeme" not in envark and "__RANDOM__" not in envark
    assert os.stat(os.path.join(root, "stacks", "ark", ".env")).st_mode & 0o777 == 0o600

    # Benutzer: Großbuchstaben erlaubt, gleiche Namen in anderer Schreibweise nicht
    run(env, "set-user", "Chefin", "admins", HASH)
    run(env, "set-user", "freund.1", "players", HASH)
    run(env, "set-user", "freund.1", "players", HASH.replace("def", "neu"))
    run(env, "set-user", "chefin", "players", HASH, ok=False)
    run(env, "set-user", "-x", "players", HASH, ok=False)
    run(env, "set-user", "a b", "players", HASH, ok=False)
    run(env, "set-user", "x", "root", HASH, ok=False)
    run(env, "check-user", "Chefin", "admins")
    run(env, "check-user", "Hein ron", "admins", ok=False)
    users = load(root, "users.yml")["users"]
    assert [u["username"] for u in users] == ["Chefin", "freund.1"], users
    assert users[1]["hash"].endswith("$neu")
    assert os.stat(os.path.join(root, "users.yml")).st_mode & 0o777 == 0o600
    # Passwortänderung bei bestehendem Benutzer fordert Abmelden an
    flag = json.loads(read(env["GS_DASHBOARD_DIR"], ".gs-restart"))
    assert flag["revoke"] == ["freund.1"], flag

    run(env, "generate")
    dash = env["GS_DASHBOARD_DIR"]
    text = read(dash, "config.yaml")
    assert text.startswith("# gameserver-stack: generiert")
    assert os.stat(os.path.join(dash, "config.yaml")).st_mode & 0o777 == 0o600
    cfg = yaml.safe_load(text)
    titles = [a["title"] for a in cfg["actions"]]
    for t in ("Start ARK Survival Evolved", "Stop ARK Survival Evolved", "Einstellungen · ARK Survival Evolved",
              "Alle Einstellungen · ARK Survival Evolved", "Start Garry's Mod", "Alle Einstellungen · Garry's Mod",
              "Gateway neu starten", "Passwort ändern"):
        assert t in titles, t
    for a in cfg["actions"]:
        assert "shell" not in a and isinstance(a["exec"], list), a
    stop = next(a for a in cfg["actions"] if a["title"] == "Stop ARK Survival Evolved")
    assert stop["acls"] == ["spiel_ark"], "Freunde müssen stoppen dürfen"
    pw = next(a for a in cfg["actions"] if a["title"] == "Passwort ändern")
    assert pw["acls"] == ["konto"] and [x["type"] for x in pw["arguments"]] == ["password", "password"]
    acts = {a["title"]: a for a in cfg["actions"]}
    assert acts["Alle Einstellungen · Garry's Mod"]["acls"] == ["leitung_gmod"]
    # Ein Formular pro Spiel: alle Einstellungen als Felder, vorbelegt mit den aktuellen Werten
    allark = acts["Alle Einstellungen · ARK Survival Evolved"]
    fields = {a["name"]: a for a in allark["arguments"]}
    assert allark["acls"] == ["leitung_ark"] and allark["exec"][1:4] == ["settings", "ark", "leitung"], allark
    assert "MAP={{ s_map }}" in allark["exec"] and "SRV_ADMIN_PWD={{ s_srv_admin_pwd }}" in allark["exec"]
    assert fields["s_difficulty"]["choices"][4] == {"value": "5.0", "title": "bis Level 150 (wie offiziell)"}
    assert fields["s_srv_admin_pwd"]["type"] == "password" and "default" not in fields["s_srv_admin_pwd"]
    assert fields["s_srv_pwd"]["type"] == "regex:[A-Za-z0-9_-]{0,32}"
    assert fields["s_pve"] == {"name": "s_pve", "title": "Nur PvE (Spieler können sich nicht angreifen)",
                               "type": "checkbox", "default": "0"}, fields["s_pve"]
    assert fields["s_map_position"]["default"] == "1"
    acls = {a["name"]: a for a in cfg["accessControlLists"]}
    assert acls["mit_ark"]["matchUsernames"] == ["freund.1"] and "matchUsergroups" not in acls["mit_ark"], \
        "das Spieler-Formular sehen nur reine Mitspieler, Leitung und Admins haben ihr eigenes"
    assert acts["Neuen Server anlegen"]["acls"] == ["admins"]
    assert {c["value"] for c in acts["Neuen Server anlegen"]["arguments"][0]["choices"]} >= {"arkse", "minecraft"}
    assert [d["title"] for d in cfg["dashboards"]] == ["Spiele", "Verwaltung", "Konto"]
    assert cfg["dashboards"][1]["acls"] == ["admins"]
    placed = {c["title"] for d in cfg["dashboards"] for f in d["contents"] for c in f.get("contents", [])
              if "title" in c}
    assert set(acts) <= placed, f"Aktionen ohne Platz im Dashboard: {set(acts) - placed}"
    setmap = acts["Einstellungen · ARK Survival Evolved"]
    assert setmap["acls"] == ["mit_ark"] and setmap["exec"][1:] == ["settings", "ark", "spieler", "MAP={{ s_map }}"]
    assert [a["name"] for a in setmap["arguments"]] == ["s_map"] and setmap["arguments"][0]["default"] == "TheIsland"
    assert cfg["defaultPolicy"] == {"showDiagnostics": False, "showLogList": False, "showVersionNumber": False}
    assert {u["username"] for u in cfg["authLocalUsers"]["users"]} == {"Chefin", "freund.1"}
    assert len(cfg["entities"]) == 5
    for g in ("ark", "gmod", "forest", "asa", "vps"):
        assert os.path.exists(os.path.join(dash, "entities", f"{g}.json"))
    ent = {e["name"]: e for e in cfg["entities"]}
    assert ent["g_ark"]["acls"] == ["spiel_ark"], "Karte muss vom Spielrecht abhängen"
    assert ent["vps"]["acls"] == ["admins"], "Befehl für den VPS enthält einen privaten Schlüssel"
    assert os.stat(os.path.join(dash, "entities", "vps.json")).st_mode & 0o777 == 0o600
    assert cfg["dashboards"][1]["contents"][0]["entity"] == "vps"

    wcfg = json.loads(read(root, "generated", "watcher.json"))
    assert [g["name"] for g in wcfg["games"]] == ["ark", "gmod", "forest", "asa"]

    fwd = read(root, "generated", "gateway", "forward.sh")
    assert "--dport 7777:7778 -j DNAT --to-destination 172.30.0.10" in fwd
    assert "-s 10.10.10.1 -p tcp --dport 1337 -j DNAT --to-destination 172.30.0.3:1337" in fwd
    assert "27020" not in fwd, "RCON darf nicht weitergeleitet werden"
    vps = read(root, "generated", "vps", "gs-forward.sh")
    assert "CLIENT=10.10.10.2" in vps and "s/.* dev" in vps and "-o $WG -d $CLIENT -j DROP" in vps
    assert "-p udp --dport 7777:7799 -j DNAT" in vps and "-p tcp --dport 25565:25574 -j DNAT" in vps, vps
    assert "7779" not in vps, "das VPS-Skript hängt nicht von einzelnen Spielen ab"
    for script in (fwd, vps):
        subprocess.run(["sh", "-n"], input=script, text=True, check=True)
    core = read(root, "generated", "core.env")
    assert f"STACK_ROOT={root}" in core and "GAMES_NETWORK=gs_games" in core

    # vps-rules gibt nur aus und schreibt nichts
    before = read(dash, "config.yaml")
    assert run(env, "vps-rules").stdout == vps
    assert read(dash, "config.yaml") == before

    # Ungültige Angaben werden mit Meldung abgelehnt
    def game(i, **kw):
        return lambda g: g["games"][i].update(kw)
    expect_invalid(env, root, game(1, ports=["27015/udp"]), "Port 27015/udp")
    expect_invalid(env, root, game(1, ports=["1337/tcp"]), "außerhalb")
    expect_invalid(env, root, game(1, ports=["40000/udp"]), "außerhalb")
    gw = lambda **kw: (lambda g: g["gateway"].update(kw))  # noqa: E731
    expect_invalid(env, root, gw(public_ports=["1300-1400/tcp"]), "enthält Port 1337/tcp")
    expect_invalid(env, root, gw(public_ports=["7777-7799/udp", "7790-7800/udp"]), "überschneidet")
    expect_invalid(env, root, gw(public_ports=["1-60000/udp"]), "zu groß")
    expect_invalid(env, root, gw(public_host="a b"), "public_host")
    expect_invalid(env, root, game(1, leaders="Dennis"), "leaders")
    expect_invalid(env, root, game(1, info=[{"title": "x", "key": "A", "value": "b"}]), "info")
    expect_invalid(env, root, game(1, settings=[{"key": "PW", "title": "PW", "type": "text"}]), "pattern")
    expect_invalid(env, root, game(1, settings=[{"key": "PW", "title": "PW", "type": "text",
                                                 "pattern": "[^a]{1,2}"}]), "pattern")
    expect_invalid(env, root, game(1, settings=[{"key": "GAME_PORT", "title": "P", "choices": ["1"]}]),
                   "nicht über das Dashboard")
    expect_invalid(env, root, game(1, ports=["70000/udp"]), "ungültig")
    expect_invalid(env, root, game(1, ports=["7778-7777/udp"]), "ungültig")
    expect_invalid(env, root, game(1, title="Zeile\niptables -F"), "Titel")
    expect_invalid(env, root, game(1, title="<b>x</b>"), "Titel")
    expect_invalid(env, root, game(1, title="ARK Survival Evolved"), "schon von einem anderen Spiel")
    expect_invalid(env, root, game(1, ip="172.30.0.1"), "nicht nutzbar")
    expect_invalid(env, root, game(1, ip="kaputt"), "keine gültige IP")
    expect_invalid(env, root, game(1, settings=[{"key": "GAME_IP", "title": "IP", "choices": ["x"]}]), "GAME_IP")
    expect_invalid(env, root, game(1, settings=[{"key": "MAP", "title": "Map", "choices": ["a;b"]}]), "unerlaubte")
    expect_invalid(env, root, lambda g: g["gateway"].update(vps_public_if="eth0; touch /tmp/x"), "Interface")
    expect_invalid(env, root, lambda g: g["watcher"].update(interval_seconds=0), "interval_seconds")
    expect_invalid(env, root, lambda g: g["games"][1].pop("title"), "'title' fehlt")
    expect_invalid(env, root, lambda g: g["games"].append(dict(g["games"][1], name="g-x", title="X")), "IP")
    expect_invalid(env, root, lambda g: g.update(gateway="kaputt"), "Abschnitt")
    with open(os.path.join(root, "games.yml"), encoding="utf-8") as f:
        orig = f.read()
    with open(os.path.join(root, "games.yml"), "w", encoding="utf-8") as f:
        f.write("games: [unvollständig\n")
    assert "kein gültiges YAML" in run(env, "generate", ok=False).stderr
    with open(os.path.join(root, "games.yml"), "w", encoding="utf-8") as f:
        f.write(orig)
    # WireGuard-Port des VPS ist für Spiele tabu
    os.makedirs(os.path.join(root, "wireguard"), exist_ok=True)
    with open(os.path.join(root, "wireguard", "wg0.conf"), "w") as f:
        f.write("[Peer]\nEndpoint = 203.0.113.1:27025\n")
    assert "WireGuard" in run(env, "generate", ok=False).stderr
    os.unlink(os.path.join(root, "wireguard", "wg0.conf"))

    # remove-game: Stack wird weggeräumt, IP nicht sofort neu vergeben, Rest von games.yml bleibt
    run(env, "remove-game", "gmod")
    assert not os.path.exists(os.path.join(root, "stacks", "gmod"))
    assert len(os.listdir(os.path.join(root, "stacks", ".entfernt"))) == 2
    assert not os.path.exists(os.path.join(dash, "entities", "gmod.json"))
    gy = read(root, "games.yml")
    assert "name: gmod" not in gy and "# Kommentar am Ende bleibt erhalten" in gy
    run(env, "generate")
    run(env, "add-game", "gmod2", "garrysmod")
    ips = {g["name"]: g["ip"] for g in load(root, "games.yml")["games"]}
    assert ips["gmod2"] == "172.30.0.11", ips  # .11 war gmod, ist wieder frei (Container entfernt)
    print("Generator: ok")


def test_self_passwd(root, env):
    e = dict(env, OT_USERNAME="freund.1", NEUES_PASSWORT="kurz", WIEDERHOLEN="kurz")
    assert "zu kurz" in run(e, "self-passwd", ok=False).stderr
    e.update(NEUES_PASSWORT="einlangespasswort", WIEDERHOLEN="anders123456")
    assert "nicht überein" in run(e, "self-passwd", ok=False).stderr
    e.update(WIEDERHOLEN="einlangespasswort", OT_USERNAME="unbekannt")
    run(e, "self-passwd", ok=False)
    e.update(OT_USERNAME="freund.1")
    old = load(root, "users.yml")["users"][1]["hash"]
    os.unlink(os.path.join(env["GS_DASHBOARD_DIR"], ".gs-restart"))
    run(e, "self-passwd")
    u = load(root, "users.yml")["users"][1]
    assert u["hash"] != old and u["group"] == "players"
    from argon2 import PasswordHasher
    PasswordHasher().verify(u["hash"], "einlangespasswort")
    cfg = load(env["GS_DASHBOARD_DIR"], "config.yaml")
    assert next(x for x in cfg["authLocalUsers"]["users"] if x["username"] == "freund.1")["password"] == u["hash"]
    assert json.loads(read(env["GS_DASHBOARD_DIR"], ".gs-restart"))["revoke"] == ["freund.1"]
    # Sitzungen widerrufener Benutzer werden gelöscht, die anderen auf 30 Tage ab Anmeldung begrenzt
    now, year, day = int(time.time()), 31556952, 86400
    sessions = {"providers": {"local": {"sessions": {
        "a": {"username": "freund.1", "expiry": now + year},
        "b": {"username": "Chefin", "expiry": now + year - 3600},          # vor einer Stunde angemeldet
        "c": {"username": "Chefin", "expiry": now + year - 40 * day},      # vor 40 Tagen angemeldet
        "d": {"username": "Chefin", "expiry": now + 10 * day},             # schon gekürzt
        "e": {"username": "Chefin", "expiry": now - 5}}}}}                 # abgelaufen
    dump(sessions, env["GS_DASHBOARD_DIR"], "sessions.yaml")
    run(env, "purge-sessions")
    left = load(env["GS_DASHBOARD_DIR"], "sessions.yaml")["providers"]["local"]["sessions"]
    assert sorted(left) == ["b", "d"], left
    assert left["b"]["expiry"] == now + 30 * day - 3600 and left["d"]["expiry"] == now + 10 * day, left
    run(env, "purge-sessions")   # zweiter Lauf ändert nichts mehr
    assert load(env["GS_DASHBOARD_DIR"], "sessions.yaml")["providers"]["local"]["sessions"] == left
    sys.path.insert(0, os.path.join(REPO, "app"))
    saved = {k: os.environ.get(k) for k in ("GS_DASHBOARD_DIR", "STACK_ROOT")}
    os.environ["GS_DASHBOARD_DIR"], os.environ["STACK_ROOT"] = env["GS_DASHBOARD_DIR"], root
    import importlib
    import watcher
    importlib.reload(watcher)
    for k, v in saved.items():
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    assert not watcher.sessions_need_trim(now)
    left["neu"] = {"username": "Chefin", "expiry": now + year}
    dump({"providers": {"local": {"sessions": left}}}, env["GS_DASHBOARD_DIR"], "sessions.yaml")
    assert watcher.sessions_need_trim(now)
    four = time.mktime(time.strptime("2026-06-01 04:10", "%Y-%m-%d %H:%M"))
    st = {}
    watcher.nightly_session_trim(st, four - 3600)     # 3 Uhr: nichts
    assert not os.path.exists(os.path.join(env["GS_DASHBOARD_DIR"], ".gs-restart"))
    watcher.nightly_session_trim(st, four)
    assert json.loads(read(env["GS_DASHBOARD_DIR"], ".gs-restart")) == {"revoke": []}
    os.unlink(os.path.join(env["GS_DASHBOARD_DIR"], ".gs-restart"))
    watcher.nightly_session_trim(st, four + 600)      # am selben Tag nicht noch einmal
    assert not os.path.exists(os.path.join(env["GS_DASHBOARD_DIR"], ".gs-restart"))
    print("Passwort ändern: ok")


def test_vps(root, env):
    """VPS verbinden: Schlüssel, wg0.conf fürs Gateway, Befehl für den VPS, Anzeige im Dashboard."""
    import base64
    sys.path.insert(0, os.path.join(REPO, "app"))
    import vps
    import watcher
    # Schlüssel wie wg genkey/pubkey (RFC 7748, Abschnitt 6.1)
    alice = bytes.fromhex("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")
    alice_pub = "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a"
    assert vps.pubkey(base64.b64encode(alice).decode()) == base64.b64encode(bytes.fromhex(alice_pub)).decode()
    bob = bytes.fromhex("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb")
    shared = "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742"
    assert vps.x25519(bob, bytes.fromhex(alice_pub)).hex() == shared
    k = vps.genkey()
    assert vps.valid_key(k) and vps.valid_key(vps.pubkey(k)) and not vps.valid_key("abc")

    wg = os.path.join(root, "wireguard", "wg0.conf")
    info_path = os.path.join(root, "generated", "vps", "command.json")
    for args, needle in ((["300.1.2.3", "51820", "sslip"], "IPv4"),
                         (["127.0.0.1", "51820", "sslip"], "kann nicht"),
                         (["198.51.100.20", "7777", "sslip"], "Bereich für Spiele"),
                         (["198.51.100.20", "443", "sslip"], "belegt"),
                         (["198.51.100.20", "0", "sslip"], "zwischen 1 und 65535"),
                         (["198.51.100.20", "abc", "sslip"], "zwischen 1 und 65535"),
                         (["198.51.100.20", "51820", "domain", ""], "Eigene Domain"),
                         (["198.51.100.20", "51820", "domain", "spiele"], "Eigene Domain"),
                         (["198.51.100.20", "51820", "domain", "a;b.de"], "Eigene Domain")):
        p = run(env, "vps-setup", "--", *args, ok=False)
        assert needle in p.stderr, (args, p.stderr)
    assert not os.path.exists(wg)

    with open(os.path.join(root, "games.yml"), "a", encoding="utf-8") as f:
        f.write("# Kommentar bleibt beim Einrichten erhalten\n")
    p = run(env, "vps-setup", "--", "198.51.100.20", "51900", "sslip", "", "0")
    assert "Neue Schlüssel erzeugt" in p.stdout and "UDP  51900" in p.stdout, p.stdout
    assert "https://198-51-100-20.sslip.io" in p.stdout and "ssh root@198.51.100.20" in p.stdout
    conf = read(wg)
    assert conf.startswith(vps.MARK) and "Endpoint = 198.51.100.20:51900" in conf, conf
    assert "AllowedIPs = 10.10.10.1/32" in conf and "PersistentKeepalive = 25" in conf
    assert "PostUp = sh /config/forward/forward.sh up" in conf and "PostDown = sh /config/forward/forward.sh down" in conf
    for path in (wg, os.path.join(root, "wireguard", "vps.key"), info_path):
        assert os.stat(path).st_mode & 0o777 == 0o600, path
    w = vps.parse_wg_conf(conf)
    vps_key = read(root, "wireguard", "vps.key").strip()
    assert w["publickey"] == vps.pubkey(vps_key) and w["port"] == 51900
    gw = load(root, "games.yml")["gateway"]
    assert gw["public_host"] == "198.51.100.20" and gw["dashboard_domain"] == "198-51-100-20.sslip.io", gw
    assert "# Kommentar bleibt beim Einrichten erhalten" in read(root, "games.yml")
    assert os.path.exists(os.path.join(root, "generated", ".watcher-poke"))

    info = json.loads(read(info_path))
    cmd = info["command"]
    assert cmd.startswith(" bash <(echo '") and cmd.endswith("' | base64 -d | gunzip)"), cmd[:40]
    assert len(cmd) < 5000, f"Befehl zu lang zum Einfügen: {len(cmd)}"
    script = vps.unpack(cmd)
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)
    if shutil.which("shellcheck"):
        subprocess.run(["shellcheck", "-s", "bash", "-"], input=script, text=True, check=True)
    assert script.rstrip().endswith('main "$@"'), "abgeschnittenes Einfügen darf nichts ausführen"
    assert f"PrivateKey = {vps_key}" in script and f"PublicKey = {vps.pubkey(w['private_key'])}" in script
    assert "ListenPort = 51900" in script and "AllowedIPs = 10.10.10.2/32" in script
    assert "198-51-100-20.sslip.io {" in script and "reverse_proxy 10.10.10.2:1337" in script
    assert "@hash path */PasswordHash */PasswordHash/*" in script and "max_size 64KB" in script
    # Anmeldeversuche: Caddy markiert sie, fail2ban sperrt nach 10 in 10 Minuten (getestet auf Ubuntu 26.04)
    assert "@login path */LocalUserLogin */LocalUserLogin/*" in script and "header @login X-Gs-Login 1" in script
    assert "fail2ban" in script and "@@" not in script, "alle Platzhalter ersetzt"
    f2b = script.split("<<'GS_EOF_F2BJ'\n")[1].split("GS_EOF_F2BJ")[0]
    assert "maxretry = 10" in f2b and "port = http,https" in f2b and vps.CADDY_LOG in f2b, f2b
    assert '"X-Gs-Login":\\["1"\\]' in script.split("<<'GS_EOF_F2BF'\n")[1].split("GS_EOF_F2BF")[0]
    # Ubuntu 26.04 sperrt per AppArmor eigene Skripte in wg-quick: Weiterleitungen als eigener Dienst
    assert "PostUp =" not in script and "ExecStart=/etc/wireguard/gs-forward.sh up" in script
    assert "WantedBy=wg-quick@wg0.service" in script and "systemctl restart gs-forward" in script
    assert "swapon /swapfile" in script
    rules = [ln for ln in read(root, "generated", "vps", "gs-forward.sh").splitlines()
             if not ln.lstrip().startswith("#") or ln.startswith("#!")]
    assert "\n".join(rules[1:]) in script, "Weiterleitungs-Skript ohne Kommentare im Befehl"
    fwd_part = script.split("<<'GS_EOF_FORWARD'\n")[1].split("GS_EOF_FORWARD")[0]
    assert fwd_part.startswith("#!/bin/sh\n" + vps.MARK + "\n"), "zweiter Lauf erkennt die eigene Datei"
    for part in ("GS_EOF_WG", "GS_EOF_CADDY", "GS_EOF_F2BF", "GS_EOF_F2BJ"):
        assert vps.MARK in script.split(f"<<'{part}'\n")[1].split(part)[0], part
    assert "  TCP  25565-25574  Minecraft" in script and "  UDP  51900        WireGuard" in script, script
    assert info["endpoint"] == "198.51.100.20:51900" and info["url"] == "https://198-51-100-20.sslip.io"
    assert info["since"], info
    assert cmd in run(env, "vps-command").stdout
    assert run(env, "vps-command", "--script").stdout == script
    run(env, "generate")
    assert json.loads(read(info_path)) == info, "unverändert: gleicher Befehl, gleicher Stand"
    p = run(env, "vps-setup", "--", "198.51.100.20", "51900", "sslip", "", "0")
    assert "derselbe wie vorher" in p.stdout and "Schlüssel bleiben gleich" in p.stdout, p.stdout
    assert json.loads(read(info_path)) == info

    cfg = load(env["GS_DASHBOARD_DIR"], "config.yaml")
    acts = {a["title"]: a for a in cfg["actions"]}
    setup = acts["VPS verbinden"]
    form = {a["name"]: a for a in setup["arguments"]}
    assert setup["acls"] == ["admins"] and setup["exec"][2:4] == ["vps-setup", "--"], setup
    assert form["vps_ip"]["default"] == "198.51.100.20" and form["wg_port"]["default"] == "51900"
    assert form["dashboard"]["default"] == "sslip" and form["neue_schluessel"]["type"] == "checkbox"
    assert "VPS-Skript anzeigen" not in acts and acts["Verbindung prüfen"]["acls"] == ["admins"]
    # Der WireGuard-Port ist für Spiele gesperrt
    expect_invalid(env, root, lambda g: g["gateway"].update(public_ports=["51850-51950/udp"]), "WireGuard")

    # Andere Domain: Schlüssel bleiben, Befehl ändert sich
    p = run(env, "vps-setup", "--", "198.51.100.20", "51900", "domain", "Spiele.Example.de", "0")
    assert "Schlüssel bleiben gleich" in p.stdout, p.stdout
    assert read(root, "wireguard", "vps.key").strip() == vps_key
    assert vps.parse_wg_conf(read(wg))["private_key"] == w["private_key"]
    assert load(root, "games.yml")["gateway"]["dashboard_domain"] == "spiele.example.de"
    info2 = json.loads(read(info_path))
    assert "spiele.example.de {" in vps.unpack(info2["command"]) and info2["command"] != cmd
    form = {a["name"]: a for a in next(a for a in load(env["GS_DASHBOARD_DIR"], "config.yaml")["actions"]
                                       if a["title"] == "VPS verbinden")["arguments"]}
    assert form["dashboard"]["default"] == "domain" and form["domain"]["default"] == "spiele.example.de"
    # Nur im Heimnetz: kein Caddy, keine Regeln für 80/443
    run(env, "vps-setup", "--", "198.51.100.20", "51900", "aus", "", "0")
    s3 = vps.unpack(json.loads(read(info_path))["command"])
    assert "DOMAIN=''" in s3 and "TCP  443" not in s3 and "reverse_proxy" not in s3
    subprocess.run(["bash", "-n"], input=s3, text=True, check=True)
    # Neue IP: public_host folgt, wenn es die alte IP war
    run(env, "vps-setup", "--", "198.51.100.21", "51900", "sslip", "", "0")
    assert load(root, "games.yml")["gateway"]["public_host"] == "198.51.100.21"
    # Neue Schlüssel: alte wg0.conf wird gesichert
    run(env, "vps-setup", "--", "198.51.100.21", "51820", "sslip", "", "1")
    assert read(root, "wireguard", "vps.key").strip() != vps_key
    assert any(f.startswith("wg0.conf.vorher-") for f in os.listdir(os.path.join(root, "wireguard")))
    # Eine von Hand angelegte wg0.conf (Version 1) wird nur mit Haken ersetzt
    with open(wg, "w", encoding="utf-8") as f:
        f.write("[Interface]\nPrivateKey = x\nPostUp = sh /config/forward/forward.sh up\n"
                "PostDown = sh /config/forward/forward.sh down\n[Peer]\nEndpoint = 1.2.3.4:51900\n")
    run(env, "generate")
    assert not os.path.exists(info_path), "von Hand eingerichtet: kein Befehl"
    p = run(env, "vps-setup", "--", "198.51.100.21", "51820", "sslip", "", "0", ok=False)
    assert "nicht über dieses Formular" in p.stderr, p.stderr
    run(env, "vps-setup", "--", "198.51.100.21", "51820", "sslip", "", "1")
    assert os.path.exists(info_path)

    # Anzeige im Dashboard: nur Text in der Statusdatei, das HTML steht in der Vorlage
    on = vps.status_fields(info, "verbunden", True)
    # Der Befehl (mit privatem Schlüssel) steht nur da, solange der Tunnel nicht steht
    assert on["Command"] == "" and "anzeigen" in on["Note"] and on["Title"] == "Tunnel: verbunden", on
    off = vps.status_fields(info, "noch keine Verbindung zum VPS", False)
    assert off["Open"] == "1" and off["Command"] == cmd and off["Note"] == "", off
    show = [a for a in load(root, "dash", "config.yaml")["actions"] if a["title"] == "Befehl für den VPS anzeigen"]
    assert show and show[0]["acls"] == ["admins"] and show[0]["exec"][-1] == "vps-command", show
    assert "Noch nicht eingerichtet" in vps.status_fields(None, "", False)["Title"]
    for f in (vps.status_fields(None, "", False), vps.status_fields(None, "x", True, manual=True), on,
              json.loads(read(root, "dash", "entities", "vps.json")) if os.path.exists(os.path.join(root, "dash", "entities", "vps.json")) else on):
        assert set(f) == set(vps.STATUS_KEYS), "OliveTin verlangt alle Felder der Vorlage"
    assert set(re.findall(r"\.CurrentEntity\.(\w+)", vps.STATUS_TEMPLATE)) == set(vps.STATUS_KEYS)
    assert "von Hand" in vps.status_fields(None, "verbunden", True, manual=True)["Text"]
    assert vps.status_fields(dict(info, url="javascript:alert(1)"), "x", False)["Url"] == ""
    assert "{{ .CurrentEntity.Command }}</textarea>" in vps.STATUS_TEMPLATE
    assert not re.search(r"{{\s*[a-zA-Z0-9_]+\s*}}", vps.STATUS_TEMPLATE), "OliveTin würde {{ end }} umschreiben"
    assert watcher.handshake_text(0, 1000) == ("noch keine Verbindung zum VPS", False)
    assert watcher.handshake_text(900, 1000) == ("verbunden", True)
    assert watcher.handshake_text(100, 1000)[0].startswith("unterbrochen seit")
    # Heimnetz-Sperre auf Unraid: Skript für die iptables des Hosts
    import gs
    iso = gs.isolation_script("172.30.0.0/24", "172.30.0.2", "172.30.0.3")
    subprocess.run(["sh", "-n"], input=iso, text=True, check=True)
    assert "-I DOCKER-USER -s 172.30.0.0/24 -j GS-ISOLATE" in iso and "-I INPUT -s 172.30.0.0/24 -j GS-ISOLATE-IN" in iso
    assert iso.index("-s 172.30.0.2 -j RETURN") < iso.index("-d 192.168.0.0/16 -j DROP"), "Gateway ausgenommen"
    assert iso.index("-d 172.30.0.3 -j DROP") < iso.index("-d 172.30.0.0/24 -j RETURN"), "Dashboard gesperrt"
    assert iso.index("--dport 53 -j RETURN") < iso.index("-d 10.0.0.0/8 -j DROP"), "DNS bleibt erlaubt"
    assert iso.count("-D DOCKER-USER") == 1 and "while" in iso, "mehrfach ausführbar ohne doppelte Sprünge"
    # Der Hilfscontainer reicht seinen Suchpfad ohne sbin weiter: das Skript setzt den des Hosts selbst,
    # und alle Meldungen gehen auf die Fehlerausgabe, die Docker bei einem Abbruch zurückgibt
    assert 0 < iso.index("PATH=/usr/local/sbin:") < iso.index("exec 1>&2") < iso.index("command -v iptables"), iso
    assert "/usr/sbin" in iso.splitlines()[1] and "export PATH" in iso.splitlines()[1]
    off = gs.isolation_script("172.30.0.0/24", "172.30.0.2", "172.30.0.3", on=False)
    assert "-X GS-ISOLATE" in off and "-I DOCKER-USER" not in off and "AUS" in off
    for bad in (("172.30.0.0/24; reboot", "172.30.0.2", "172.30.0.3"), ("172.30.0.0/24", "x", "172.30.0.3")):
        try:
            gs.isolation_script(*bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    print("VPS-Verbindung: ok")


def test_template_admin(root, env):
    """Erster Admin aus dem Unraid-Template: anlegen, Passwort zurücksetzen, sonst nichts anfassen."""
    os.environ.update(STACK_ROOT=root, GS_NO_DOCKER="1", GS_DASHBOARD_DIR=env["GS_DASHBOARD_DIR"])
    sys.path.insert(0, os.path.join(REPO, "app"))
    import gs
    from argon2 import PasswordHasher
    ph = PasswordHasher()
    original = read(root, "users.yml")

    def users():
        return {u["username"]: u for u in load(root, "users.yml")["users"]}

    def ensure(name, pw):
        os.environ.update(GS_ADMIN_USER=name, GS_ADMIN_PASSWORD=pw)
        with gs.lock():
            gs.ensure_template_admin()

    ensure("Chef", "vorlagenpasswort1")
    chef = users()["Chef"]
    assert chef["group"] == "admins" and ph.verify(chef["hash"], "vorlagenpasswort1")
    assert os.stat(os.path.join(root, "generated", ".template-admin")).st_mode & 0o777 == 0o600
    ensure("Chef", "vorlagenpasswort1")
    assert users()["Chef"]["hash"] == chef["hash"], "gleiches Template: nichts ändern"
    data = load(root, "users.yml")
    next(u for u in data["users"] if u["username"] == "Chef")["hash"] = HASH
    dump(data, root, "users.yml")
    ensure("Chef", "vorlagenpasswort1")
    assert users()["Chef"]["hash"] == HASH, "im Dashboard geändertes Passwort bleibt"
    sessions = {"providers": {"local": {"sessions": {
        "a": {"username": "Chef", "expiry": int(time.time()) + 86400},
        "b": {"username": "Chefin", "expiry": int(time.time()) + 86400}}}}}
    dump(sessions, env["GS_DASHBOARD_DIR"], "sessions.yaml")
    ensure("Chef", "neuesvorlagenpw2")
    assert ph.verify(users()["Chef"]["hash"], "neuesvorlagenpw2"), "neues Passwort im Template setzt zurück"
    assert list(load(env["GS_DASHBOARD_DIR"], "sessions.yaml")["providers"]["local"]["sessions"]) == ["b"]
    data = load(root, "users.yml")
    data["users"] = [u for u in data["users"] if u["group"] != "admins"]
    dump(data, root, "users.yml")
    ensure("Chef", "neuesvorlagenpw2")
    assert users()["Chef"]["group"] == "admins", "ohne Admin wird der aus dem Template neu angelegt"
    before = read(root, "users.yml")
    for name, pw in (("chef", "nochmalneuespw3"), ("Chef", "kurz"), ("a b", "langespasswort4"), ("", "")):
        ensure(name, pw)
        assert read(root, "users.yml") == before, (name, pw)
    with open(os.path.join(root, "users.yml"), "w", encoding="utf-8") as f:
        f.write(original)
    for k in ("GS_ADMIN_USER", "GS_ADMIN_PASSWORD"):
        os.environ.pop(k)
    print("Admin aus dem Template: ok")


def test_watcher_logic():
    sys.path.insert(0, os.path.join(REPO, "app"))
    os.environ.setdefault("STACK_ROOT", "/tmp")
    import watcher
    s = watcher.GameState()
    lim = 600
    assert watcher.decide(s, 0, True, "t1", None, lim) == ("Läuft, startet noch oder antwortet nicht", False)
    assert watcher.decide(s, 10, True, "t1", 0, lim)[1] is False and s.idle_since == 10
    # einzelne Fehlabfrage setzt den Zähler nicht zurück
    assert watcher.decide(s, 300, True, "t1", None, lim)[1] is False and s.idle_since == 10
    assert watcher.decide(s, 611, True, "t1", 0, lim)[1] is True
    s = watcher.GameState()
    watcher.decide(s, 0, True, "t1", 0, lim)
    watcher.decide(s, 500, True, "t1", 2, lim)
    assert s.idle_since is None, "Spieler setzen den Zähler zurück"
    watcher.decide(s, 600, True, "t1", 0, lim)
    assert watcher.decide(s, 900, True, "t2", 0, lim)[1] is False, "Neustart des Containers setzt zurück"
    assert watcher.safe_text('<img src=x onerror=alert(1)>') == "img srcx onerroralert(1)"
    assert watcher.safe_text("TheIsland") == "TheIsland"
    # Fehlende Map (Garry's Mod läuft dann weiter, antwortet aber nicht): der Grund kommt aus dem Server-Log
    log = ("CModelLoader::Map_IsValid:  No such map 'maps/ttt_minecraft_b5.bsp'\n"
           "map load failed: ttt_minecraft_b5 not found or invalid\n")
    msg = watcher.log_problem(log)
    assert msg == "Läuft ohne Map: ttt_minecraft_b5 fehlt auf dem Server (aktive Workshop-Sammlung?)", msg
    assert watcher.log_problem("Connection to Steam servers successful.") is None and watcher.log_problem("") is None
    assert watcher.log_problem("map load failed: <b>x</b> not found or invalid") is None
    test_ram_warning(watcher)
    print("Watcher-Logik: ok")


def test_ram_warning(watcher):
    gb = 1024 ** 3

    def stats(used, limit, **detail):
        return {"memory_stats": {"usage": int(used * gb), "limit": int(limit * gb),
                                 "stats": {k: int(v * gb) for k, v in detail.items()}}}
    # Datei-Cache zählt nicht mit (cgroup v2 und v1), ohne Grenze gilt der RAM von Unraid
    assert watcher.ram_usage(stats(15, 16, active_file=2, inactive_file=3), 64 * gb) == (10 * gb, 16 * gb)
    assert watcher.ram_usage(stats(15, 16, total_active_file=2, total_inactive_file=3, active_file=0), 0) == (10 * gb, 16 * gb)
    assert watcher.ram_usage(stats(8, 10 ** 6), 32 * gb) == (8 * gb, 32 * gb)
    for empty in (None, {}, {"memory_stats": {}}):
        assert watcher.ram_usage(empty, 32 * gb) is None
    s = watcher.GameState()
    assert watcher.ram_status(s, (8 * gb, 16 * gb)) == ("8.0 von 16 GB (50\u00a0%)", "")
    assert "RAM fast voll" in watcher.ram_status(s, (14 * gb, 16 * gb))[1]
    assert watcher.ram_status(s, (13.2 * gb, 16 * gb))[1], "zwischen 80 und 85 % bleibt die Warnung an"
    assert not watcher.ram_status(s, (12 * gb, 16 * gb))[1]
    assert not watcher.ram_status(s, (13.2 * gb, 16 * gb))[1], "von unten warnt sie erst ab 85 %"
    assert watcher.ram_status(s, None) == ("-", "")
    text, warning = watcher.ram_status(s, (15.5 * gb, 16 * gb), int(1.5 * gb))
    assert text.endswith(", Swap 1.5 GB") and "Swap wird benutzt" in warning, (text, warning)
    assert watcher.ram_status(s, (8 * gb, 16 * gb), 50 * 1024 ** 2) == ("8.0 von 16 GB (50\u00a0%)", ""), "kleine Mengen sind normal"
    for code, out, want in ((0, b"1610612736\n", 1610612736), (1, b"", 0), (0, b"max", 0), (0, None, 0)):
        fake = type("C", (), {"exec_run": lambda self, cmd, **kw: type("R", (), {"exit_code": code, "output": out})})()
        assert watcher.swap_used(fake) == want, out

    # handle(): Werte landen in der Statusdatei, nach einem Abbruch wegen RAM steht der Grund dort
    class Api:
        def stats(self, cid, stream, one_shot):
            assert (stream, one_shot) == (False, True)
            return stats(15, 16)

    class Cont:
        id, labels = "x", {"gs.game": "ramtest"}

        def __init__(self, status, oom):
            self.status, self.attrs = status, {"State": {"OOMKilled": oom, "StartedAt": "t1"}}

    class Client:
        api = Api()

        def __init__(self, cont):
            self.containers = type("C", (), {"get": staticmethod(lambda name: cont)})
    got = []
    orig, watcher.write_entity = watcher.write_entity, lambda name, data, state, now: got.append(data)
    try:
        game = {"name": "ramtest", "title": "Test", "query": {"type": "none"}}
        for cont in (Cont("running", False), Cont("exited", True), Cont("exited", False)):
            watcher.handle(Client(cont), game, watcher.GameState(), 0)
    finally:
        watcher.write_entity = orig
    assert "RAM fast voll" in got[0]["Warning"] and got[0]["StateText"].startswith("Läuft"), got[0]
    assert got[1]["StateText"] == watcher.OOM_TEXT and got[1]["Ram"] == "-" and not got[1]["Warning"], got[1]
    assert got[2]["StateText"] == "Gestoppt", got[2]


def test_ram(root, env):
    """RAM-Grenze: Standard 16 GB in allen Vorlagen, beim Anlegen wählbar, später änderbar (nur Admins)."""
    for t in sorted(os.listdir(os.path.join(REPO, "templates"))):
        assert "\nMEM_LIMIT=16g\n" in read(REPO, "templates", t, ".env"), t
    os.environ.update(STACK_ROOT=root, GS_NO_DOCKER="1", GS_DASHBOARD_DIR=env["GS_DASHBOARD_DIR"])
    sys.path.insert(0, os.path.join(REPO, "app"))
    import gs
    for mem, text in (("16g", "16 GB"), ("16G", "16 GB"), ("512m", "512 MB"), ("", "keine Grenze"),
                      ("0", "keine Grenze"), (None, "keine Grenze"), ("17179869184", "17179869184")):
        assert gs.ram_text(mem) == text, (mem, gs.ram_text(mem))

    p = run(env, "dash-add-game", "garrysmod", "ram8", "8")
    assert "RAM-Grenze: 8 GB." in p.stdout and "\nMEM_LIMIT=8g\n" in read(root, "stacks", "ram8", ".env"), p.stdout
    p = run(env, "dash-add-game", "garrysmod", "ramstd", "")
    assert "RAM-Grenze: 16 GB." in p.stdout and "\nMEM_LIMIT=16g\n" in read(root, "stacks", "ramstd", ".env")
    p = run(env, "add-game", "ram0", "garrysmod", "--ram", "0")
    assert "RAM-Grenze: keine Grenze." in p.stdout and "\nMEM_LIMIT=\n" in read(root, "stacks", "ram0", ".env")
    games_before = read(root, "games.yml")
    for bad in ("abc", "2000", "1.5", "16g", " 8;id", "-1"):
        assert "RAM-Grenze" in run(env, "dash-add-game", "garrysmod", "ramx", bad, ok=False).stderr, bad
        assert not os.path.exists(os.path.join(root, "stacks", "ramx")), bad
    assert read(root, "games.yml") == games_before

    def acts():
        return {a["title"]: a for a in load(env["GS_DASHBOARD_DIR"], "config.yaml")["actions"]}

    run(env, "generate")  # add-game ohne --apply erzeugt das Dashboard nicht neu
    add = acts()["Neuen Server anlegen"]
    ram_arg = {a["name"]: a for a in add["arguments"]}["ram"]
    assert ram_arg["default"] == "16" and ram_arg["type"] == "regex:[0-9]{1,4}" and add["exec"][-2:] == ["{{ ram }}", "{{ uebernehmen }}"]
    ch = acts()["RAM-Grenze ändern"]
    assert ch["acls"] == ["admins"] and ch["exec"][1:] == ["ram", "{{ spiel }}", "{{ ram }}"], ch
    desc = {a["name"]: a for a in ch["arguments"]}["ram"]["description"]
    assert "ram8 8 GB" in desc and "ram0 keine Grenze" in desc, desc

    p = run(env, "set-ram", "--", "ram8", "12")
    assert "12 GB (vorher 8 GB)" in p.stdout and "\nMEM_LIMIT=12g\n" in read(root, "stacks", "ram8", ".env")
    assert "ram8 12 GB" in {a["name"]: a for a in acts()["RAM-Grenze ändern"]["arguments"]}["ram"]["description"]
    p = run(env, "set-ram", "--", "ram8", "12", ok=False)
    assert p.returncode == 3 and "schon 12 GB" in p.stdout, p.stdout
    for bad in (("nichtda", "8"), ("ram8", ""), ("ram8", "99999"), ("ram8", "x")):
        assert run(env, "set-ram", "--", *bad, ok=False).returncode not in (0, 3), bad
    assert "\nMEM_LIMIT=12g\n" in read(root, "stacks", "ram8", ".env")
    total = gs.host_ram_gb()
    if total and total < 1024:
        assert "Unraid hat nur etwa" in run(env, "set-ram", "--", "ram8", "1024").stdout
    # Eigene Vorlage, deren docker-compose.yml MEM_LIMIT nicht kennt: klare Meldung statt Wirkungslosigkeit
    compose = os.path.join(root, "stacks", "ram0", "docker-compose.yml")
    orig = read(compose)
    with open(compose, "w", encoding="utf-8") as f:
        f.write("".join(ln for ln in orig.splitlines(True) if "MEM_LIMIT" not in ln))
    assert "wertet MEM_LIMIT nicht aus" in run(env, "set-ram", "--", "ram0", "8", ok=False).stderr
    with open(compose, "w", encoding="utf-8") as f:
        f.write(orig)
    for n in ("ram8", "ramstd", "ram0"):
        run(env, "dash-remove-game", n, n)
    print("RAM-Grenze: ok")


def test_workshop(root, env):
    """Garry's Mod: Workshop-Sammlungen (nur Admins), Spielmodus, TTT-Werte als Lua-Datei. Steam ersetzt."""
    os.environ.update(STACK_ROOT=root, GS_NO_DOCKER="1", GS_DASHBOARD_DIR=env["GS_DASHBOARD_DIR"])
    sys.path.insert(0, os.path.join(REPO, "app"))
    import argparse
    import contextlib
    import io
    import gs

    def item(i, title, tags=(), app=4000, banned=0):
        return {"publishedfileid": i, "result": 1, "consumer_app_id": app, "title": title, "banned": banned,
                "tags": [{"tag": t} for t in tags]}
    files = {"100": item("100", "Unsere TTT-Sammlung <script>$(id)</script>"),
             "101": item("101", "ttt_minecraft_b5", ["Addon", "map"]),
             "102": item("102", "TTT Waffen", ["Addon", "weapon"]),
             "103": item("103", "Unter-Sammlung"),
             "104": item("104", "ttt_67thway_v14", ["map"]),
             "105": item("105", "Gesperrt", banned=1),
             "106": item("106", "Fremdes Spiel", app=440),
             "200": item("200", "Sandbox-Kram"),
             "201": item("201", "Wiremod", ["Addon", "tool"]),
             "300": item("300", "Einzelnes Addon", ["Addon"]),
             "400": item("400", "TF2-Sammlung", app=440)}
    colls = {"100": [("101", 0), ("102", 0), ("103", 2), ("105", 0), ("106", 0), ("102", 0)],
             "103": [("104", 0), ("100", 2)], "200": [("201", 0), ("102", 0)], "400": []}
    calls = []

    def fake_post(method, params):
        ids = [v for k, v in params.items() if k.startswith("publishedfileids[")]
        calls.append((method, ids))
        if method == "GetPublishedFileDetails":
            return {"publishedfiledetails": [files.get(i, {"publishedfileid": i, "result": 9}) for i in ids]}
        return {"collectiondetails": [
            {"publishedfileid": i, "result": 1,
             "children": [{"publishedfileid": c, "filetype": t} for c, t in colls[i]]} if i in colls else
            {"publishedfileid": i, "result": 9} for i in ids]}
    gs.steam_post = fake_post

    def ws(op, *values, fail=False, code=0):
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                gs.cmd_workshop(argparse.Namespace(name="gmod2", op=op, values=list(values)))
        except SystemExit as e:
            assert (fail and e.code not in (0, None, 3)) or (code and e.code == code), (e.code, out.getvalue())
            return out.getvalue()
        assert not fail and not code, f"hätte nicht klappen sollen: {out.getvalue()}"
        return out.getvalue()
    sdir = os.path.join(root, "stacks", "gmod2")
    gf = os.path.join(sdir, "gs-files")
    assert "Noch keine" in ws("list")
    out = ws("add", "https://steamcommunity.com/sharedfiles/filedetails/?id=100&searchtext=")
    assert "hinzugefügt und aktiv" in out and "Welche Maps darin stecken" in out, out
    assert "ttt_67thway_v14" not in out, "Maps aus Titeln zu raten führt zu Maps, die es nicht gibt"
    data = json.loads(read(sdir, "workshop.json"))["entries"]
    assert data[0]["items"] == ["101", "102", "104"], "verschachtelt, ohne Doppelte, Gesperrtes und Fremdes"
    assert "<" not in data[0]["title"] and "$" not in data[0]["title"], data[0]["title"]
    # Eine Sammlung lädt der Server selbst, für SteamCMD bleibt nichts übrig
    assert "WORKSHOP_PARAMS=+host_workshop_collection 100\n" in read(sdir, ".env")
    assert "+map ${MAP} ${WORKSHOP_PARAMS:-} ${EXTRA_PARAMS}" in read(sdir, "docker-compose.yml")
    assert read(gf, "addons.txt") == "", read(gf, "addons.txt")
    assert 'ipairs({"101", "102", "104"})' in read(gf, "gameserver_stack_workshop.lua")
    assert os.stat(os.path.join(gf, "user.sh")).st_mode & 0o111, "user.sh muss ausführbar sein"
    assert "/opt/custom" in read(gf, "user.sh") and "workshop_download_item 4000" in read(gf, "user.sh")
    assert "schon da und aktiv" in ws("add", "100", code=3)
    ws("add", "200")
    ws("add", "https://steamcommunity.com/sharedfiles/filedetails/?id=300")
    for bad, needle in (("https://example.org/x", "kein Link"), ("999", "gibt es im Steam Workshop nicht"),
                        ("400", "nicht zu Garry's Mod"), ("1;id", "kein Link"), ("", "kein Link")):
        assert needle in ws("add", bad, fail=True), bad
    # Weitere Sammlungen und einzelne Addons: nur das, was nicht schon in der ersten Sammlung steckt
    assert "WORKSHOP_PARAMS=+host_workshop_collection 100\n" in read(sdir, ".env")
    assert read(gf, "addons.txt") == "201\n300\n", read(gf, "addons.txt")
    # Ältere docker-compose.yml ohne die Variable: gs ergänzt sie
    dc_path = os.path.join(sdir, "docker-compose.yml")
    dc_now = read(dc_path)
    with open(dc_path, "w", encoding="utf-8") as f:
        f.write(dc_now.replace(" ${WORKSHOP_PARAMS:-}", ""))
    g2 = gs.find_game(gs.validate(gs.load_cfg()), "gmod2")
    gs.prepare_game_files(g2)
    assert read(dc_path) == dc_now
    # Sammlung von Hand in EXTRA_PARAMS: nicht doppelt übergeben
    gs.set_env_value(os.path.join(sdir, ".env"), "EXTRA_PARAMS", "+host_workshop_collection 200")
    err = io.StringIO()
    with contextlib.redirect_stdout(err), contextlib.redirect_stderr(err):
        gs.prepare_game_files(g2)
    assert "WORKSHOP_PARAMS=\n" in read(sdir, ".env") and "Bitte dort entfernen" in err.getvalue(), err.getvalue()
    assert read(gf, "addons.txt") == "101\n104\n300\n", read(gf, "addons.txt")
    gs.set_env_value(os.path.join(sdir, ".env"), "EXTRA_PARAMS", "")
    gs.prepare_game_files(g2)
    data = {e["id"]: e for e in json.loads(read(sdir, "workshop.json"))["entries"]}
    assert data["300"]["kind"] == "addon" and data["300"]["items"] == ["300"], data["300"]

    # Dashboard: Workshop nur für Admins, Map-Vorschläge aus aktiven Sammlungen, TTT für die Spielleitung
    run(env, "generate")
    conf = load(root, "dash", "config.yaml")
    acts = {a["title"]: a for a in conf["actions"]}
    add, lst = acts["Workshop-Sammlung hinzufügen · Garry's Mod"], acts["Workshop-Sammlungen · Garry's Mod"]
    assert add["acls"] == ["admins"] and lst["acls"] == ["admins"], (add["acls"], lst["acls"])
    assert add["exec"][-4:] == ["workshop", "gmod2", "add", "{{ link }}"] and add["arguments"][0]["type"].startswith("regex:")
    boxes = {a["name"]: a for a in lst["arguments"]}
    assert boxes["w_100"]["type"] == "checkbox" and boxes["w_100"]["default"] == "1", boxes["w_100"]
    assert "Sammlung, 3 Addons" in boxes["w_100"]["title"] and "<" not in boxes["w_100"]["title"]
    assert "100={{ w_100 }}" in lst["exec"] and lst["exec"][-1] == "entfernen={{ entfernen }}", lst["exec"]
    # Jede Sammlung mit Link zum Reinsehen (Beschreibungen sind in OliveTin HTML)
    for wid in ("100", "200", "300"):
        d = boxes[f"w_{wid}"]["description"]
        assert f'<a href="https://steamcommunity.com/sharedfiles/filedetails/?id={wid}" target="_blank"' in d, d
    assert "Angehakt = aktiv" in boxes["w_100"]["description"] and "Angehakt" not in boxes["w_200"]["description"]
    assert "filedetails/?id=100" in run(env, "workshop", "gmod2", "list").stdout
    assert [c["value"] for c in boxes["entfernen"]["choices"]] == ["-", "100", "200", "300"]
    form = {a["name"]: a for a in acts["Alle Einstellungen · Garry's Mod"]["arguments"]}
    assert "type" not in form["s_map"] and "suggestions" not in form["s_map"], "Auswahlliste, keine freie Eingabe"
    # Solange der Server seine Maps nicht gemeldet hat: nur die beiden, die zum Spiel gehören
    assert [c["value"] for c in form["s_map"]["choices"]] == ["gm_construct", "gm_flatgrass"], form["s_map"]
    assert form["s_map"]["default"] == "gm_flatgrass" and "nachdem der Server einmal" in form["s_map"]["description"]
    assert conf["enableCustomJs"] is True and gs.MAP_OFF_MARK in read(root, "dash", "custom-webui", "custom.js")
    assert read(gf, "gameserver_stack_maps.lua").count("gameserver_stack_maps.json") >= 1
    wj = {x["name"]: x for x in json.loads(read(root, "generated", "watcher.json"))["games"]}
    assert wj["gmod2"]["maps_report"].endswith("/garrysmod/data/gameserver_stack_maps.json") and "maps_report" not in wj["ark"]

    # Der Server meldet seine Maps (fremder Text: Unsinn und HTML fliegen raus)
    import importlib
    import watcher
    importlib.reload(watcher)
    st = watcher.GameState()
    report = {"all": ["gm_construct", "gm_flatgrass", "eigene_map", "ttt_a", "ttt_b", "gm_sand", "lose_map",
                      "<img src=x onerror=alert(1)>", 7],
              "workshop": ["ttt_a", "ttt_b", "gm_sand", "lose_map"],
              "addons": {"101": ["ttt_a", 'x" onclick="alert(1)'], "104": ["ttt_b"], "201": ["gm_sand"],
                         "abc": ["boese"], "999": "kein-array"},
              "mounted": ["101", "102", 104, "201", "300", "x<y"]}
    assert watcher.update_maps("gmod2", "kein json", st) is False and watcher.update_maps("gmod2", None, st) is False
    assert watcher.update_maps("gmod2", json.dumps(report), st) is True
    assert watcher.update_maps("gmod2", json.dumps(report), st) is False, "gleiche Meldung: nichts zu tun"
    stored = json.loads(read(sdir, "maps.json"))
    assert set(stored["addons"]) == {"101", "104", "201"} and stored["addons"]["101"] == ["ttt_a"], stored
    assert "<" not in read(sdir, "maps.json") and stored["mounted"] == ["101", "102", "104", "201", "300"], stored

    def map_field():
        run(env, "generate")
        acts_now = {a["title"]: a for a in load(root, "dash", "config.yaml")["actions"]}
        f = {a["name"]: a for a in acts_now["Alle Einstellungen · Garry's Mod"]["arguments"]}["s_map"]
        on = [c["value"] for c in f["choices"] if gs.MAP_OFF_MARK not in c["title"]]
        off = [c["value"] for c in f["choices"] if gs.MAP_OFF_MARK in c["title"]]
        assert [c["value"] for c in f["choices"]] == on + off, "ausgeschaltete Sammlungen stehen ganz unten"
        return on, off, f
    on, off, f = map_field()
    assert on == ["eigene_map", "gm_construct", "gm_flatgrass", "gm_sand", "lose_map", "ttt_a", "ttt_b"] and not off, f
    assert f["default"] == "gm_flatgrass" and "onerror" not in str(f) and "boese" not in str(f), f
    # Wer nur mitspielt, bekommt dieselbe Liste
    mit = {a["title"]: a for a in load(root, "dash", "config.yaml")["actions"]}["Einstellungen · Garry's Mod"]
    assert mit["arguments"][0]["choices"] == f["choices"]

    # Sammlung aus: ihre Maps stehen ganz unten und lassen sich nicht mehr einstellen
    ws("off", "200")
    on, off, f = map_field()
    assert "gm_sand" not in on and "ttt_a" in on and "lose_map" in on and off == ["gm_sand"], f
    assert f["choices"][-1]["title"] == "gm_sand · Sammlung aus: Sandbox-Kram", f
    err = run(env, "set-settings", "gmod2", "spieler", "MAP=gm_sand", ok=False).stderr
    assert "ausgeschalteten Sammlung Sandbox-Kram" in err and "MAP=gm_flatgrass\n" in read(sdir, ".env"), err
    # Beim nächsten Start meldet der Server die Maps der ausgeschalteten Sammlung nicht mehr: sie bleiben gemerkt
    later = dict(report, all=[m for m in report["all"] if m != "gm_sand"],
                 addons={"101": ["ttt_a"], "104": ["ttt_b"]}, mounted=["101", "102", "104", "300"])
    assert watcher.update_maps("gmod2", json.dumps(later), st) is True
    on, off, f = map_field()
    assert "gm_sand" not in on and off == ["gm_sand"], f
    # Alle Sammlungen aus: Workshop-Maps ohne Zuordnung gibt es dann auch nicht mehr
    ws("off", "100")
    ws("off", "300")
    on, off, f = map_field()
    assert on == ["eigene_map", "gm_construct", "gm_flatgrass"] and off == ["ttt_a", "ttt_b", "gm_sand"], f
    for wid in ("100", "200", "300"):
        ws("on", wid)
    # Eine Map, die der Server nicht hat, lässt sich auf keinem Weg einstellen
    for cmd in (["set-setting", "--", "gmod2", "MAP", "ttt_gibtsnicht"],
                ["set-settings", "gmod2", "leitung", "MAXPLAYERS=8", "MAP=ttt_gibtsnicht"]):
        assert "gibt es auf dem Server nicht" in run(env, *cmd, ok=False).stderr, cmd
    e = read(sdir, ".env")
    assert "MAP=gm_flatgrass\n" in e and "MAXPLAYERS=12\n" in e, "abgelehnt heißt: nichts geändert"
    assert "Map: ttt_a" in run(env, "set-settings", "gmod2", "spieler", "MAP=ttt_a").stdout
    # Sammlung der eingestellten Map aus: deutlicher Hinweis, das Formular verlangt eine neue Wahl
    assert "bitte eine andere Map wählen" in ws("off", "100")
    on, off, f = map_field()
    assert f["default"] == "-" and on[0] == "-" and "ttt_a" in off and "Eingestellt ist ttt_a" in f["description"], f
    out = run(env, "set-settings", "gmod2", "leitung", "MAP=-", "MAXPLAYERS=16").stdout
    assert "Map" not in out and "MAP=ttt_a\n" in read(sdir, ".env"), "ohne Wahl bleibt die Map unverändert"
    assert "andere Map" not in ws("on", "100")
    run(env, "set-setting", "--", "gmod2", "MAP", "gm_flatgrass")
    # Eine aktive Sammlung, mit der der Server noch nie lief
    data = json.loads(read(sdir, "workshop.json"))
    assert gs.map_groups("gmod2", [dict(data["entries"][0], items=["555"], title="Neu")])[1][-1] == ("Neu", "offen", [])

    # Datei aus dem Container lesen: nur normale Dateien, keine Links
    import tarfile

    def archive(members):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for info, payload in members:
                tar.addfile(info, io.BytesIO(payload) if payload is not None else None)
        return buf.getvalue()

    class FakeContainer:
        def __init__(self, blob, size):
            self.blob, self.size = blob, size

        def get_archive(self, path):
            return iter([self.blob[:100], self.blob[100:]]), {"size": self.size}
    info = tarfile.TarInfo("gameserver_stack_maps.json")
    info.size = 5
    assert watcher.read_container_file(FakeContainer(archive([(info, b"hallo")]), 5), "/x") == "hallo"
    link = tarfile.TarInfo("gameserver_stack_maps.json")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc/shadow"
    assert watcher.read_container_file(FakeContainer(archive([(link, None)]), 0), "/x") is None
    assert watcher.read_container_file(FakeContainer(b"kein tar", 8), "/x") is None
    assert watcher.read_container_file(FakeContainer(archive([(info, b"hallo")]), 10 ** 9), "/x") is None
    assert form["s_gamemode"]["suggestions"]["terrortown"] == "Trouble in Terrorist Town (TTT)"
    assert form["s_ttt_traitor_pct"]["default"] == "0.25" and form["s_ttt_karma"]["type"] == "checkbox"
    assert "Workshop" in run(env, "info", "gmod2", "leitung").stdout

    # Dashboard-Formular: an/aus und entfernen, unbekannte IDs werden abgelehnt
    out = ws("set", "100=1", "200=0", "300=1", "entfernen=-")
    assert "Sandbox-Kram (Sammlung, 2 Addons): aus" in out, out
    assert read(gf, "addons.txt") == "300\n", read(gf, "addons.txt")
    assert "Keine Änderung" in ws("set", "100=1", "200=0", "300=1", "entfernen=-", code=3)
    for bad in (["999=1"], ["100=ja"], ["entfernen=999"], ["100"]):
        ws("set", *bad, fail=True)
    out = ws("set", "100=1", "200=0", "300=1", "entfernen=300")
    assert "entfernt" in out and "300" not in json.loads(read(sdir, "workshop.json"))["entries"].__repr__()
    ws("off", "100")
    assert "schon aus" in ws("off", "100", code=3)
    ws("on", "200")
    ws("remove", "999", fail=True)

    # Start: aktive Sammlungen neu abfragen, ohne Netz gilt der letzte Stand
    colls["200"] = [("201", 0)]
    calls.clear()
    run_pre = gs.prepare_game_files
    run_pre(gs.find_game(gs.validate(gs.load_cfg()), "gmod2"), refresh=True)
    assert calls and all("100" not in ids_ for _, ids_ in calls), "inaktive Sammlungen fragt der Start nicht ab"
    assert json.loads(read(sdir, "workshop.json"))["entries"][1]["items"] == ["201"]

    def offline(method, params):
        raise OSError("Netz weg")
    gs.steam_post = offline
    err = io.StringIO()
    with contextlib.redirect_stdout(err), contextlib.redirect_stderr(err):
        run_pre(gs.find_game(gs.validate(gs.load_cfg()), "gmod2"), refresh=True)
    assert "letzte Stand" in err.getvalue() and "WORKSHOP_PARAMS=+host_workshop_collection 200\n" in read(sdir, ".env")
    assert "nicht erreichbar" in ws("add", "300", fail=True)
    gs.steam_post = fake_post
    ws("off", "200")  # damit spätere Starts in den Tests kein Netz brauchen

    # TTT-Werte und Spielmodus: über das Formular in die .env und als Lua-Datei auf den Server
    run(env, "set-settings", "gmod2", "leitung", "GAMEMODE=terrortown", "TTT_TRAITOR_PCT=0.3", "TTT_KARMA=0",
        "MAP=gm_construct")
    e = read(sdir, ".env")
    assert "GAMEMODE=terrortown\n" in e and "TTT_TRAITOR_PCT=0.3\n" in e and "TTT_KARMA=0\n" in e, e
    lua = read(gf, "gameserver_stack_settings.lua")
    assert '["terrortown"] = {' in lua and '{"ttt_traitor_pct", "0.3"},' in lua and '{"ttt_karma", "0"},' in lua, lua
    assert '{"ttt_haste", "1"},' in lua and "GetConVar(w[1])" in lua and "engine.ActiveGamemode()" in lua
    for bad in (["GAMEMODE=terror town"], ["GAMEMODE=../x"], ["TTT_TRAITOR_PCT=0.9"], ["MAP=a b"]):
        run(env, "set-settings", "gmod2", "leitung", *bad, ok=False)
    run(env, "set-settings", "gmod2", "spieler", "GAMEMODE=sandbox", ok=False)
    run(env, "set-settings", "gmod2", "spieler", "MAP=eigene_map")
    dc = read(sdir, "docker-compose.yml")
    assert "+gamemode ${GAMEMODE:-sandbox}" in dc and "./gs-files:/opt/custom:ro" in dc, dc

    def mut(fn):
        def f(g):
            fn([x for x in g["games"] if x["name"] == "gmod2"][0])
        return f
    expect_invalid(env, root, mut(lambda x: x.update(workshop="steam")), "workshop kennt nur")
    expect_invalid(env, root, mut(lambda x: x["settings"].append(
        {"key": "X", "title": "X", "type": "text", "pattern": "[a-z]{1,9}", "convar": "sv_x"})), "convar gibt es nur")
    expect_invalid(env, root, mut(lambda x: x["settings"].append(
        {"key": "X", "title": "X", "choices": ["1"], "convar": "sv_x; quit"})), "convar muss")
    expect_invalid(env, root, mut(lambda x: x["settings"].append(
        {"key": "X", "title": "X", "type": "text", "pattern": "[a-z]{1,9}", "suggestions": ["A B"]})), "Vorschlag")
    expect_invalid(env, root, lambda g: [x for x in g["games"] if x["name"] == "ark"][0]["settings"].append(
        {"key": "X", "title": "X", "choices": ["1"], "convar": "sv_x"}), "convar gibt es nur")
    print("Garry's Mod Workshop und TTT: ok")


def test_user_sh():
    """user.sh im Spiel-Container: SteamCMD-Attrappe, Addons als .gma und als alte gepackte .bin."""
    import lzma
    sys.path.insert(0, os.path.join(REPO, "app"))
    import gs
    base = tempfile.mkdtemp(prefix="usersh-")
    try:
        src, server, steam = (os.path.join(base, d) for d in ("custom", "server", "steamcmd"))
        addons, cfg = (os.path.join(server, "garrysmod", d) for d in ("addons", "cfg"))
        for d in (src, steam, addons, cfg, os.path.join(base, "data")):
            os.makedirs(d)
        sh = os.path.join(base, "user.sh")
        for path, text in ((sh, gs.USER_SH), (os.path.join(src, "gameserver_stack_maps.lua"), "-- lua"),
                           (os.path.join(cfg, "srcds_workshop_ids.txt"), '// x\n"gameserver_stack"\n{\n}\n'),
                           (os.path.join(addons, "eigenes.gma"), "GMADeigen")):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        for name, blob in (("11.gma", b"GMAD\x03neu"), ("22_legacy.bin", lzma.compress(b"GMAD\x03alt", lzma.FORMAT_ALONE)),
                           ("33.bin", b"kaputt")):
            with open(os.path.join(base, "data", name), "wb") as f:
                f.write(blob)
        # Lädt 22 erst beim zweiten Anlauf, 44 nie
        with open(os.path.join(steam, "steamcmd.sh"), "w") as f:
            f.write(f"""#!/bin/bash
echo lauf >> "{base}/laeufe"
work=$(sed -n 's/^force_install_dir //p' "$2")
for id in $(sed -n 's/^workshop_download_item 4000 //p' "$2"); do
  [ "$id" = 22 ] && [ "$(wc -l < "{base}/laeufe")" -lt 2 ] && continue
  for f in "{base}/data/$id"[._]*; do
    [ -e "$f" ] && mkdir -p "$work/steamapps/workshop/content/4000/$id" && cp "$f" "$work/steamapps/workshop/content/4000/$id/"
  done
done
""")
        os.chmod(os.path.join(steam, "steamcmd.sh"), 0o755)
        env = dict(os.environ, GS_CUSTOM=src, SERVER_DIR=server, STEAMCMD_DIR=steam, DATA_DIR=base)

        def start(*ids):
            with open(os.path.join(src, "addons.txt"), "w") as f:
                f.write("".join(f"{i}\n" for i in ids))
            p = subprocess.run(["bash", sh], env=env, capture_output=True, text=True)
            assert p.returncode == 0, p.stdout + p.stderr
            return p.stdout
        out = start("11", "22", "33", "44")
        assert "2 von 4 Workshop-Addons" in out and "33 ließ sich nicht entpacken" in out, out
        assert "44 ließ sich nicht laden" in out and read(base, "laeufe").count("lauf") == 3, out
        assert sorted(os.listdir(addons)) == ["eigenes.gma", "gameserver_stack_11.gma", "gameserver_stack_22.gma"]
        assert read(addons, "gameserver_stack_22.gma") == "GMAD\x03alt"
        assert not os.listdir(cfg), "die Liste früherer Versionen kommt weg"
        assert os.path.exists(os.path.join(server, "garrysmod", "lua", "autorun", "server", "gameserver_stack_maps.lua"))
        start("22")
        assert sorted(os.listdir(addons)) == ["eigenes.gma", "gameserver_stack_22.gma"]
        start()
        assert os.listdir(addons) == ["eigenes.gma"] and sorted(os.listdir(server)) == ["garrysmod"]
    finally:
        shutil.rmtree(base)
    print("user.sh für Garry's Mod: ok")


def test_game_sh(root):
    """game.sh mit Docker-Attrappe: Eingaben prüfen, setenv nur für freigegebene Schlüssel."""
    fake = tempfile.mkdtemp(prefix="fakebin-")
    try:
        with open(os.path.join(fake, "docker"), "w") as f:
            f.write("#!/bin/sh\necho \"docker $*\" >> \"$FAKE_LOG\"\n[ \"$1\" = inspect ] && echo false\nexit 0\n")
        os.chmod(os.path.join(fake, "docker"), 0o755)
        logf = os.path.join(fake, "log")
        env = {"STACK_ROOT": root, "FAKE_LOG": logf, "GS_HOME": REPO, "GS_PYTHON": sys.executable,
               "GS_DASHBOARD_DIR": os.path.join(root, "dash"), "PATH": os.environ.get("PATH", "")}
        script = read(GAME_SH).replace("export PATH=/usr/local/sbin", f"export PATH={fake}:/usr/local/sbin")
        script = script.replace('env -i PATH="$PATH" HOME=/root', f'env -i PATH="$PATH" HOME=/root FAKE_LOG={logf}')
        sh = os.path.join(fake, "game.sh")
        with open(sh, "w") as f:
            f.write(script)

        def gs(*a):
            return subprocess.run(["bash", sh, *a], env=env, capture_output=True, text=True)
        for bad in (["start", "../x"], ["start", "ark;id"], ["start", "a b"], ["start", "nichtda"],
                    ["setenv", "ark", "MAP", "$(id)"], ["setenv", "ark", "MAP", "a/b"],
                    ["setenv", "ark", "GAME_IP", "1.2.3.4"], ["setenv", "ark", "map", "x"],
                    ["gateway", "stop"]):
            r = gs(*bad)
            assert r.returncode != 0, (bad, r.stdout)
        for bad in (["setenv", "ark", "MAP", "Gibtsnicht"], ["setenv", "ark", "SRV_ADMIN_PWD", "kurz"],
                    ["setenv", "ark", "SRV_PWD", "mit leer"], ["setenv", "ark", "DIFFICULTY", "9.0"]):
            r = gs(*bad)
            assert r.returncode != 0, (bad, r.stdout)
        r = gs("setenv", "ark", "MAP", "Ragnarok")
        assert r.returncode == 0, r.stdout + r.stderr
        assert "MAP=Ragnarok\n" in read(root, "stacks", "ark", ".env")
        r = gs("setenv", "ark", "SRV_ADMIN_PWD", "-Geheim_12345")
        assert r.returncode == 0 and "Admin-Passwort geändert" in r.stdout, r.stdout + r.stderr
        assert "Geheim_12345" not in r.stdout, "geheime Werte dürfen nicht in der Ausgabe stehen"
        assert "SRV_ADMIN_PWD=-Geheim_12345\n" in read(root, "stacks", "ark", ".env")
        r = gs("setenv", "ark", "SRV_PWD", "")
        assert r.returncode == 0 and "SRV_PWD=\n" in read(root, "stacks", "ark", ".env"), r.stdout + r.stderr
        r = gs("setenv", "ark", "XP_MULT", "2.0")
        assert r.returncode == 0 and "Erfahrung (XP): 2x" in r.stdout, r.stdout + r.stderr
        envfile = read(root, "stacks", "ark", ".env").replace("SRV_ADMIN_PWD=", "SRV_ADMIN_PWD=changeme#")
        with open(os.path.join(root, "stacks", "ark", ".env"), "w") as f:
            f.write(envfile)
        r = gs("start", "ark")
        assert r.returncode != 0 and "changeme" in r.stdout, r.stdout
        assert "STACK_ROOT" not in read(fake, "log")
        mcenv = os.path.join(root, "stacks", "mc", ".env")
        with open(mcenv, encoding="utf-8") as f:
            text = f.read()
        with open(mcenv, "w", encoding="utf-8") as f:
            f.write(text.replace("\nEULA=TRUE\n", "\nEULA=\n"))
        r = gs("start", "mc")
        assert r.returncode != 0 and "EULA=TRUE" in r.stdout, r.stdout
        with open(mcenv, encoding="utf-8") as f:
            text = f.read()
        with open(mcenv, "w", encoding="utf-8") as f:
            f.write(text.replace("\nEULA=\n", "\nEULA=TRUE\n"))
        r = gs("start", "mc")
        assert r.returncode == 0 and "gestartet" in r.stdout, r.stdout + r.stderr

        # Formular: mehrere Werte auf einmal, nur erlaubte Schlüssel, alles oder nichts
        envp = os.path.join(root, "stacks", "ark", ".env")
        before = read(envp)
        for bad in (["settings", "ark", "spieler", "XP_MULT=2.0"], ["settings", "ark", "gast", "MAP=TheCenter"],
                    ["settings", "ark", "leitung", "MAP=TheCenter", "XP_MULT=9.9"],
                    ["settings", "ark", "leitung", "GAME_IP=1.2.3.4"], ["settings", "ark", "leitung", "MAP"]):
            r = gs(*bad)
            assert r.returncode != 0, (bad, r.stdout)
            assert read(envp) == before, f"{bad}: bei einem Fehler darf nichts geschrieben werden"
        open(logf, "w").close()
        r = gs("settings", "ark", "leitung", "MAP=TheCenter", "XP_MULT=3.0", "PVE=1", "CROSSHAIR=0",
               "SRV_ADMIN_PWD=", "SRV_PWD=geheim")
        assert r.returncode == 0, r.stdout + r.stderr
        e = read(envp)
        assert "MAP=TheCenter\n" in e and "XP_MULT=3.0\n" in e and "PVE=True\n" in e and "CROSSHAIR=False\n" in e, e
        assert "SRV_ADMIN_PWD=changeme#" in e, "leeres Passwortfeld lässt das Passwort unverändert"
        assert "Nur PvE (Spieler können sich nicht angreifen): ja" in r.stdout and "Admin-Passwort" not in r.stdout
        assert "up -d --no-start" in read(logf), read(logf)
        dash = load(root, "dash", "config.yaml")
        form = next(a for a in dash["actions"] if a["title"] == "Alle Einstellungen · ARK Survival Evolved")
        fields = {a["name"]: a for a in form["arguments"]}
        assert fields["s_map"]["default"] == "TheCenter" and fields["s_pve"]["default"] == "1", \
            "das Formular zeigt danach die neuen Werte"
        open(logf, "w").close()
        r = gs("settings", "ark", "spieler", "MAP=TheCenter")
        assert r.returncode == 0 and "Keine Änderung" in r.stdout and read(logf) == "", r.stdout + read(logf)
        r = gs("settings", "ark", "spieler", "MAP=Ragnarok")
        assert r.returncode == 0 and "Map: Ragnarok" in r.stdout, r.stdout + r.stderr

        # BeamMP startet erst mit Schlüssel
        r = gs("start", "bng")
        assert r.returncode != 0 and "keymaster.beammp.com" in r.stdout, r.stdout
        r = gs("settings", "bng", "leitung", "AUTH_KEY=kurz")
        assert r.returncode != 0
        r = gs("settings", "bng", "leitung", "AUTH_KEY=" + "a" * 8 + "-" + "b" * 27, "PRIVATE=0",
               "SERVER_NAME=Unser BeamMP Server")
        assert r.returncode == 0 and "Servername: Unser BeamMP Server" in r.stdout, r.stdout + r.stderr
        assert "AUTH_KEY=aaaaaaaa-" in read(root, "stacks", "bng", ".env") and "aaaa" not in r.stdout
        r = gs("start", "bng")
        assert r.returncode == 0 and "gestartet" in r.stdout, r.stdout + r.stderr

        # Neustart und Update: erst das Image holen, dann stoppen und starten
        open(logf, "w").close()
        r = gs("restart", "bng")
        log = read(logf)
        assert r.returncode == 0 and "Image und Spiel" in r.stdout, r.stdout + r.stderr
        assert 0 <= log.find("pull -q") < log.find(" stop") < log.find("up -d"), log

        # RAM-Grenze: prüfen, schreiben, Container neu anlegen; unverändert heißt nichts tun
        for bad in (["ram", "ark", "abc"], ["ram", "ark", "-1"], ["ram", "ark", ""], ["ram", "ark", "4096"],
                    ["ram", "../x", "8"]):
            r = gs(*bad)
            assert r.returncode != 0, (bad, r.stdout)
        open(logf, "w").close()
        r = gs("ram", "ark", "10")
        assert r.returncode == 0 and "10 GB" in r.stdout and "nächsten Start" in r.stdout, r.stdout + r.stderr
        assert "MEM_LIMIT=10g\n" in read(root, "stacks", "ark", ".env") and "up -d --no-start" in read(logf)
        open(logf, "w").close()
        r = gs("ram", "ark", "10")
        assert r.returncode == 0 and "schon 10 GB" in r.stdout and "compose" not in read(logf), r.stdout + read(logf)
        # Workshop: Eingaben prüft gs.py, ohne Änderung startet nichts neu
        for bad in (["workshop", "gmod2", "add", "x;y"], ["workshop", "gmod2", "bogus"], ["workshop", "ark", "list"],
                    ["workshop", "gmod2", "on", "123"]):
            r = gs(*bad)
            assert r.returncode != 0, (bad, r.stdout)
        open(logf, "w").close()
        r = gs("workshop", "gmod2", "off", "100")
        assert r.returncode == 0 and "schon aus" in r.stdout and "compose" not in read(logf), r.stdout + read(logf)
        r = gs("workshop", "gmod2", "list")
        assert r.returncode == 0 and "Unsere TTT-Sammlung" in r.stdout, r.stdout + r.stderr
        r = gs("start", "gmod2")
        assert r.returncode == 0 and "gestartet" in r.stdout, r.stdout + r.stderr
        print("game.sh: ok")
    finally:
        shutil.rmtree(fake)


def test_beamng(root, env):
    """Vorlage beamng (BeamMP): Ports, Formular mit Auswahl, Häkchen und Hinweisen, Zählung offener Verbindungen."""
    p = run(env, "add-game", "bng", "beamng")
    assert "30814/tcp, 30814/udp" in p.stdout and "keymaster.beammp.com" in p.stdout, p.stdout
    p = run(env, "add-game", "bng2", "beamng")
    assert "30815/tcp, 30815/udp" in p.stdout, p.stdout
    run(env, "remove-game", "bng2")
    run(env, "generate")
    conf = load(root, "dash", "config.yaml")
    acts = {a["title"]: a for a in conf["actions"]}
    t = "BeamNG.drive (BeamMP)"
    mine, alle = acts[f"Einstellungen · {t}"], acts[f"Alle Einstellungen · {t}"]
    assert [a["name"] for a in mine["arguments"]] == ["s_map"], mine
    f = {a["name"]: a for a in alle["arguments"]}
    assert f["s_map"]["default"] == "west_coast_usa" and len(f["s_map"]["choices"]) == 15
    assert f["s_private"] == {"name": "s_private", "title": "Privat (nicht in der öffentlichen BeamMP-Serverliste)",
                              "type": "checkbox", "default": "1",
                              "description": f["s_private"]["description"]}
    assert "/mnt/cache/appdata/bng/Resources/Client" in f["s_mod_map"]["description"], f["s_mod_map"]
    assert "KI-Verkehr" in f["s_max_cars"]["title"] and "Traffic" in f["s_max_cars"]["description"]
    assert f["s_auth_key"]["type"] == "password" and "default" not in f["s_auth_key"]
    assert f["s_server_name"]["type"] == "regex:[A-Za-z0-9 _.:\\-]{3,40}", f["s_server_name"]
    wj = json.loads(read(root, "generated", "watcher.json"))
    w = [g for g in wj["games"] if g["name"] == "bng"][0]
    assert w["query"] == {"type": "tcpconn", "port": 30814} and w["map_key"] == ["MOD_MAP", "MAP"], w
    vps = read(root, "generated", "vps", "gs-forward.sh")
    assert "-p tcp --dport 30814:30823 -j DNAT" in vps and "-p udp --dport 30814:30823 -j DNAT" in vps
    run(env, "info", "bng", "leitung")
    out = run(env, "info", "bng", "leitung").stdout
    assert "/mnt/cache/appdata/bng/Resources/Client" in out and "Port: 30814" in out, out
    sys.path.insert(0, os.path.join(REPO, "app"))
    os.environ.setdefault("STACK_ROOT", root)
    import watcher
    tcp = ("  sl  local_address rem_address   st\n"
           "   0: 00000000:7872 00000000:0000 0A 0 0\n"      # lauscht auf 30834: anderer Port
           "   1: 0A00001E:785E 0100000A:9C40 01 0 0\n"      # verbunden auf 30814
           "   2: 0A00001E:785E 0100000A:9C41 01 0 0\n"
           "   3: 0A00001E:785E 0100000A:9C42 06 0 0\n")     # TIME_WAIT zählt nicht
    assert watcher.count_tcp_connections(tcp, 30814) is None, "lauscht noch nicht: startet noch"
    tcp += "   4: 00000000:785E 00000000:0000 0A 0 0\n"
    assert watcher.count_tcp_connections(tcp, 30814) == 2
    assert watcher.count_tcp_connections("kaputt\n:\n", 30814) is None
    assert watcher.map_from_env({"MOD_MAP": "", "MAP": "italy"}, ["MOD_MAP", "MAP"]) == "italy"
    assert watcher.map_from_env({"MOD_MAP": "ks_nord", "MAP": "italy"}, ["MOD_MAP", "MAP"]) == "ks_nord"
    print("BeamNG: ok")


def test_minecraft(root, env):
    """Vorlage minecraft: Hinweis, Dashboard-Knöpfe, Prüfungen, Whitelist ohne Netz und Docker."""
    p = run(env, "add-game", "mc", "minecraft")
    assert "Hinweis: Vor dem ersten Start im Dashboard die Minecraft-EULA" in p.stdout, p.stdout
    run(env, "generate")
    conf = load(root, "dash", "config.yaml")
    acts = {a["title"]: a for a in conf["actions"]}
    add, rem = acts["Spieler freischalten · Minecraft"], acts["Spieler entfernen · Minecraft"]
    assert add["acls"] == ["spiel_mc"] and rem["acls"] == ["leitung_mc"], (add, rem)
    assert add["arguments"][0]["type"] == "regex:[A-Za-z0-9_]{3,16}", add
    assert add["exec"][-4:] == ["whitelist", "mc", "add", "{{ spielername }}"], add["exec"]
    form = acts["Alle Einstellungen · Minecraft"]
    assert {a["name"] for a in form["arguments"]} >= {"s_level", "s_difficulty"} and form["acls"] == ["leitung_mc"]
    assert "Einstellungen · Minecraft" not in acts, "Minecraft hat keine Einstellungen für alle"
    # Version: Vorschläge aus der (hier vorbereiteten) Mojang-Liste, eigene Eingabe bleibt möglich
    ver = next(a for a in form["arguments"] if a["name"] == "s_version")
    assert ver["default"] == "LATEST" and list(ver["suggestions"]) == ["LATEST"], ver
    with open(os.path.join(root, "generated", "minecraft-versions.json"), "w") as f:
        json.dump({"tried": int(time.time()), "versions": ["26.1", "1.21.11", "LATEST", "kaputt;x"]}, f)
    run(env, "generate")
    form = {a["title"]: a for a in load(root, "dash", "config.yaml")["actions"]}["Alle Einstellungen · Minecraft"]
    ver = next(a for a in form["arguments"] if a["name"] == "s_version")
    assert list(ver["suggestions"]) == ["LATEST", "26.1", "1.21.11"], ver
    # Nie unter die Version der Welt: level.dat (gzip, NBT) nennt sie
    import gzip
    mcdata = tempfile.mkdtemp(prefix="gs-mcdata-")
    try:
        envp = os.path.join(root, "stacks", "mc", ".env")
        old_env = read(envp)
        with open(envp, "w") as f:
            f.write(re.sub(r"(?m)^SERVERFILES_DIR=.*$", f"SERVERFILES_DIR={mcdata}", old_env))
        os.makedirs(os.path.join(mcdata, "world"))
        nbt = (b"\x0a\x00\x00\x0a\x00\x04Data\x08\x00\x09LevelName\x00\x05world\x0a\x00\x07Version"
               b"\x03\x00\x02Id\x00\x00\x10\x45\x08\x00\x04Name\x00\x061.21.4\x08\x00\x06Series\x00\x04main\x00\x00\x00")
        with gzip.open(os.path.join(mcdata, "world", "level.dat"), "wb") as f:
            f.write(nbt)
        p = run(env, "set-setting", "--", "mc", "VERSION", "1.20.1", ok=False)
        assert "1.21.4" in p.stderr and "beschädigen" in p.stderr, p.stderr
        assert "VERSION=LATEST\n" in read(envp)
        assert "beschädigen" in run(env, "set-settings", "mc", "leitung", "VERSION=1.21.3", ok=False).stderr
        run(env, "set-settings", "mc", "leitung", "VERSION=1.20.1", "LEVEL=welt2")   # neue Welt: erlaubt
        assert "VERSION=1.20.1\n" in read(envp) and "LEVEL=welt2\n" in read(envp)
        assert "beschädigen" in run(env, "set-settings", "mc", "leitung", "LEVEL=world", ok=False).stderr
        run(env, "set-settings", "mc", "leitung", "VERSION=1.21.4", "LEVEL=world")
        run(env, "set-setting", "--", "mc", "VERSION", "26.1")
        for bad in ("1.2.3.4", "LATES", "26", "1.21.4;x", "latest"):
            run(env, "set-setting", "--", "mc", "VERSION", bad, ok=False)
        run(env, "set-setting", "--", "mc", "VERSION", "LATEST")
        with open(envp, "w") as f:
            f.write(old_env)
        # Vorhandene Daten im Zielordner: nur mit ausdrücklicher Übernahme
        e2 = dict(env, GAMEDATA_ROOT=mcdata)
        p = run(e2, "add-game", "world", "minecraft", ok=False)
        assert "liegen schon Dateien" in p.stderr and not os.path.exists(os.path.join(root, "stacks", "world")), p.stderr
        assert "liegen schon Dateien" in run(e2, "dash-add-game", "minecraft", "world", "", "0", ok=False).stderr
        assert "übernommen" in run(e2, "dash-add-game", "minecraft", "world", "", "1").stdout
        run(e2, "dash-remove-game", "world", "world")
        os.makedirs(os.path.join(mcdata, "leer"))
        run(e2, "add-game", "leer", "minecraft")
        run(e2, "remove-game", "leer")
        assert "übernommen" in run(e2, "add-game", "world", "minecraft", "--adopt").stdout
        run(e2, "remove-game", "world")
        run(env, "generate")
    finally:
        shutil.rmtree(mcdata)
    wj = json.loads(read(root, "generated", "watcher.json"))
    mc = [g for g in wj["games"] if g["name"] == "mc"][0]
    assert mc["query"] == {"type": "minecraft", "port": 25565} and mc["map_key"] == "LEVEL", mc

    def mut(key, val):
        def f(g):
            [x for x in g["games"] if x["name"] == "mc"][0][key] = val
        return f
    expect_invalid(env, root, mut("whitelist", "bedrock"), "whitelist kennt nur")
    expect_invalid(env, root, mut("map_key", "level; rm"), "map_key")
    expect_invalid(env, root, mut("query", {"type": "minecraft"}), "query.port")
    expect_invalid(env, root, mut("settings", [{"key": "OPS", "title": "Ops", "choices": ["x"]}]),
                   "nicht über das Dashboard")

    # Whitelist in-process, Mojang-Abfrage ersetzt
    os.environ.update(STACK_ROOT=root, GS_NO_DOCKER="1", GS_DASHBOARD_DIR=env["GS_DASHBOARD_DIR"])
    sys.path.insert(0, os.path.join(REPO, "app"))
    import argparse
    import contextlib
    import io
    import gs
    profiles = {"notch": ("Notch", "069a79f4-44e9-4726-a5be-fca90e38aaf5"),
                "jeb_": ("jeb_", "853c80ef-3c37-49fd-aa49-938b674adae6")}
    gs.mc_lookup = lambda n: profiles.get(n.lower())
    data = tempfile.mkdtemp(prefix="mcdata-")
    envp = os.path.join(root, "stacks", "mc", ".env")
    with open(envp, encoding="utf-8") as f:
        text = f.read().replace("SERVERFILES_DIR=/mnt/cache/appdata/mc", f"SERVERFILES_DIR={data}")
    with open(envp, "w", encoding="utf-8") as f:
        f.write(text)

    def wl(op, player=None, fail=False):
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                gs.cmd_whitelist(argparse.Namespace(name="mc", op=op, player=player))
        except SystemExit as e:
            assert fail and e.code, out.getvalue()
            return out.getvalue()
        assert not fail, f"hätte fehlschlagen sollen: {out.getvalue()}"
        return out.getvalue()
    try:
        assert "Noch niemand" in wl("list")
        assert "Gilt ab dem nächsten Start" in wl("add", "notch")  # Schreibweise kommt von Mojang
        assert "WHITELIST=Notch\n" in read(envp)
        assert "schon freigeschaltet" in wl("add", "NOTCH")
        assert "gibt es nicht" in wl("add", "Niemand123", fail=True)
        wl("add", "a;b", fail=True)
        wl("remove", "jeb_", fail=True)
        with open(os.path.join(data, "whitelist.json"), "w") as f:
            f.write("[]")
        wl("add", "jeb_")
        assert "WHITELIST=Notch,jeb_\n" in read(envp)
        assert json.loads(read(data, "whitelist.json")) == [{"uuid": profiles["jeb_"][1], "name": "jeb_"}]
        assert "Notch, jeb_" in wl("list")
        wl("remove", "NOTCH")
        assert "WHITELIST=jeb_\n" in read(envp) and os.stat(envp).st_mode & 0o777 == 0o600
        wl("remove", "jeb_")
        assert "WHITELIST=\n" in read(envp) and json.loads(read(data, "whitelist.json")) == []
        # Der Spielserver darf whitelist.json nicht auf fremde Dateien umbiegen können
        victim = os.path.join(data, "opfer.txt")
        with open(victim, "w") as f:
            f.write("bleibt")
        os.unlink(os.path.join(data, "whitelist.json"))
        os.symlink(victim, os.path.join(data, "whitelist.json"))
        wl("add", "notch")
        assert read(victim) == "bleibt", "Symlink wurde verfolgt"
        os.unlink(os.path.join(data, "whitelist.json"))
        os.link(victim, os.path.join(data, "whitelist.json"))
        wl("remove", "notch")
        assert read(victim) == "bleibt", "Hardlink wurde bearbeitet"
        gs.mc_lookup = lambda n: (_ for _ in ()).throw(RuntimeError("offline"))
        assert "nicht erreichbar" in wl("add", "jeb_", fail=True)
        out = io.StringIO()
        try:
            with contextlib.redirect_stderr(out):
                gs.cmd_whitelist(argparse.Namespace(name="ark", op="list", player=None))
            raise AssertionError("ARK hat keine Whitelist")
        except SystemExit:
            assert "hat keine Whitelist" in out.getvalue(), out.getvalue()
    finally:
        shutil.rmtree(data)
    print("Minecraft: ok")


def test_access(root, env):
    """Rechte pro Spiel, Spielleitung, Admin-Aktionen des Dashboards."""
    for u in ("Dennis", "Max"):
        run(env, "set-user", u, "players", HASH)
    run(env, "set-access", "mc", "Dennis", "leitung")
    run(env, "set-access", "ark", "Max", "aus")
    assert "Admin" in run(env, "set-access", "ark", "Chefin", "aus", ok=False).stderr
    run(env, "set-access", "ark", "Niemand", "aus", ok=False)
    run(env, "set-access", "ark", "Max", "chef", ok=False)
    games = {g["name"]: g for g in load(root, "games.yml")["games"]}
    assert games["mc"]["leaders"] == ["Dennis"] and games["ark"]["hidden_for"] == ["Max"], games
    cfg = load(root, "dash", "config.yaml")
    acl = {a["name"]: a for a in cfg["accessControlLists"]}
    assert acl["leitung_mc"]["matchUsernames"] == ["Dennis"] and acl["leitung_mc"]["matchUsergroups"] == ["admins"]
    assert "Max" not in acl["spiel_ark"]["matchUsernames"] and "Dennis" in acl["spiel_ark"]["matchUsernames"]
    assert acl["spiel_ark"]["matchUsergroups"] == ["admins"]
    assert acl["spiel_mc"]["matchUsergroups"] == ["players", "admins"], "ohne Ausnahmen sehen alle das Spiel"
    out = run(env, "show-access").stdout
    assert "Spielleitung: Dennis" in out and "Sieht das Spiel nicht: Max" in out, out
    run(env, "set-access", "mc", "Dennis", "spieler")
    assert "leaders" not in [g for g in load(root, "games.yml")["games"] if g["name"] == "mc"][0]

    # Server-Infos: Spieler sehen kein Admin-Passwort
    out = run(env, "info", "ark", "spieler").stdout
    assert "Server-Passwort" in out and "Admin-Passwort" not in out and "<VPS-Adresse>:27015" in out, out
    out = run(env, "info", "ark", "leitung").stdout
    assert "Admin-Passwort (im Spiel):" in out and "Dino-Level: 5.0" in out, out
    run(env, "accept", "mc")
    assert "EULA=TRUE\n" in read(root, "stacks", "mc", ".env")
    run(env, "accept", "ark", ok=False)

    # Benutzerverwaltung im Dashboard
    e = dict(env, PASSWORT="langespasswort1", WIEDERHOLEN="langespasswort1", OT_USERNAME="Chefin")
    run(e, "dash-add-user", "Lena", "players")
    run(e, "dash-add-user", "Lena", "players", ok=False)
    run(dict(e, WIEDERHOLEN="anders123456"), "dash-add-user", "Tom", "players", ok=False)
    run(dict(e, PASSWORT="kurz", WIEDERHOLEN="kurz"), "dash-add-user", "Tom", "players", ok=False)
    assert "selbst" in run(e, "dash-del-user", "Chefin", ok=False).stderr
    assert "letzte Admin" in run(dict(e, OT_USERNAME="Lena"), "dash-del-user", "Chefin", ok=False).stderr
    run(env, "set-access", "mc", "Lena", "leitung")
    run(env, "set-access", "ark", "Lena", "aus")
    assert read(root, "games.yml").count("Lena") == 2
    run(e, "dash-del-user", "Lena")
    assert "Lena" not in read(root, "games.yml"), "Rechte gelöschter Benutzer bleiben nicht stehen"
    run(env, "generate")

    # Server anlegen und entfernen wie aus dem Dashboard
    p = run(env, "dash-add-game", "minecraft", "mc2")
    assert "25566/tcp" in p.stdout and "Minecraft-EULA akzeptieren" in p.stdout, p.stdout
    titles = [a["title"] for a in load(root, "dash", "config.yaml")["actions"]]
    assert "Start Minecraft (mc2)" in titles, titles
    assert "genau" in run(env, "dash-remove-game", "mc2", "mc", ok=False).stderr
    run(env, "dash-remove-game", "mc2", "mc2")
    assert "Start Minecraft (mc2)" not in [a["title"] for a in load(root, "dash", "config.yaml")["actions"]]

    # template-update: alter ARK-Stack (Version 1) bekommt die neuen Einstellungen
    envp = os.path.join(root, "stacks", "ark", ".env")
    old = [ln for ln in read(envp).splitlines(True)
           if not ln.startswith(("GAME_PORT=", "QUERY_PORT=", "MAX_PLAYERS=", "DIFFICULTY=", "GAME_PARAMS="))]
    old.append("GAME_PARAMS=?MaxPlayers=12?AllowFlyerCarryPvE=True\n")
    with open(envp, "w") as f:
        f.writelines(old)
    with open(os.path.join(root, "stacks", "ark", "docker-compose.yml"), "w") as f:
        f.write("# alt\n")

    def strip(g):
        a = [x for x in g["games"] if x["name"] == "ark"][0]
        for k in ("settings", "info"):
            a.pop(k, None)

    g = load(root, "games.yml")
    strip(g)
    dump(g, root, "games.yml")
    p = run(env, "template-update", "ark")
    new_env = read(envp)
    assert "MAX_PLAYERS=12\n" in new_env and "GAME_PARAMS=?AllowFlyerCarryPvE=True\n" in new_env, new_env
    assert "GAME_PORT=7777\n" in new_env and "DIFFICULTY=5.0\n" in new_env and "MAP=TheIsland\n" in new_env, new_env
    assert "?OverrideOfficialDifficulty=" in read(root, "stacks", "ark", "docker-compose.yml")
    ark = [x for x in load(root, "games.yml")["games"] if x["name"] == "ark"][0]
    assert ark["ports"] == ["7777-7778/udp", "27015/udp"] and any(s["key"] == "XP_MULT" for s in ark["settings"])
    assert ark["hidden_for"] == ["Max"], "Zugriffsrechte bleiben beim Update erhalten"
    assert any(d.startswith(".vorher-") for d in os.listdir(os.path.join(root, "stacks", "ark")))
    assert os.stat(envp).st_mode & 0o777 == 0o600
    run(env, "generate")
    # Dasselbe als Knopf für Admins; ein falscher Name nennt die vorhandenen
    up = [a for a in load(root, "dash", "config.yaml")["actions"] if a["title"] == "Server auf neue Vorlage bringen"][0]
    assert up["acls"] == ["admins"] and up["exec"][-2:] == ["dash-template-update", "{{ spiel }}"], up
    assert "ark" in [c["value"] for c in up["arguments"][0]["choices"]]
    p = run(env, "dash-template-update", "ark")
    assert "Fertig. Das Dashboard lädt" in p.stdout and "gs apply" not in p.stdout, p.stdout
    p = run(env, "template-update", "gibtsnicht", ok=False)
    assert "Vorhandene Namen:" in p.stderr and "ark" in p.stderr, p.stderr
    print("Zugriff und Verwaltung: ok")


def test_mc_query():
    """Statusabfrage gegen einen Test-Server: gültige Antwort, Müll und übergroße Antworten."""
    import socket
    import threading
    sys.path.insert(0, os.path.join(REPO, "app"))
    os.environ.setdefault("STACK_ROOT", "/tmp")
    import watcher

    def serve(payload):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)

        def run_once():
            c, _ = srv.accept()
            c.recv(1024)
            c.sendall(payload)
            c.close()
            srv.close()
        threading.Thread(target=run_once, daemon=True).start()
        return srv.getsockname()[1]

    def packet(text):
        body = b"\x00" + watcher.mc_varint(len(text)) + text
        return watcher.mc_varint(len(body)) + body
    ok = json.dumps({"version": {"name": "26.3"}, "players": {"online": 3, "max": 10}}).encode()
    port = serve(packet(ok))
    assert watcher.query({"ip": "127.0.0.1", "query": {"type": "minecraft", "port": port}}) == (3, None)
    for bad in (b"\xff\xff\xff\xff\x0f", watcher.mc_varint(10 ** 7) + b"x", packet(b"kein json"), b""):
        port = serve(bad)
        assert watcher.query({"ip": "127.0.0.1", "query": {"type": "minecraft", "port": port}}) == (None, None)
    print("Minecraft-Abfrage: ok")


def test_entrypoint():
    """Dashboard-Neustart wartet auf laufende Aktionen, sonst bricht docker compose mittendrin ab.
    Die OliveTin-Attrappe liest die Ausgabe der Aktion über eine Pipe, wie das echte."""
    import signal
    import socket
    base = tempfile.mkdtemp(prefix="entry-")
    proc = None
    try:
        dash, app = os.path.join(base, "dash"), os.path.join(base, "app")
        os.makedirs(dash)
        os.makedirs(app)
        files = {
            "dash/config.yaml": "# gameserver-stack: generiert\n",
            "app/watcher.py": "import time\ntime.sleep(600)\n",
            "app/gs.py": f"""import os, sys
if sys.argv[1] == "purge-sessions" and os.path.exists("{dash}/.gs-restart"):
    os.unlink("{dash}/.gs-restart")
""",
            # Wie game.sh: erst die neue Konfiguration (Neustart anfordern), dann der Spielserver
            "aktion.sh": f"""touch "{dash}/.gs-restart"
for i in 1 2 3 4 5 6 7; do sleep 1; echo "Schritt $i"; done
touch "{base}/fertig"
""",
            "OliveTin": f"""#!{sys.executable}
import os, signal, subprocess, sys, time
signal.signal(signal.SIGTERM, lambda *a: os._exit(0))
with open("{base}/starts", "a") as f:
    f.write("fertig\\n" if os.path.exists("{base}/fertig") else "offen\\n")
if not os.path.exists("{base}/aktion"):
    open("{base}/aktion", "w").close()
    p = subprocess.Popen(["bash", "{base}/aktion.sh"], stdout=subprocess.PIPE)
    p.stdout.read()
    p.wait()
time.sleep(600)
""",
        }
        for name, text in files.items():
            with open(os.path.join(base, name), "w", encoding="utf-8") as f:
                f.write(text)
        os.chmod(os.path.join(base, "OliveTin"), 0o755)
        script = read(REPO, "bin", "entrypoint.sh")
        for old, new in (("/opt/gs/venv/bin/python", sys.executable), ("/opt/gs/app", app),
                         ("/usr/bin/OliveTin", os.path.join(base, "OliveTin")),
                         ("/var/run/docker.sock", os.path.join(base, "sock"))):
            assert old in script, old
            script = script.replace(old, new)
        with open(os.path.join(base, "entrypoint.sh"), "w", encoding="utf-8") as f:
            f.write(script)
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(os.path.join(base, "sock"))
        with open(os.path.join(base, "log"), "w") as out:
            proc = subprocess.Popen(["bash", os.path.join(base, "entrypoint.sh")], stdout=out, stderr=out,
                                    env=dict(os.environ, STACK_ROOT=base, GS_DASHBOARD_DIR=dash),
                                    start_new_session=True)
        starts, end = os.path.join(base, "starts"), time.time() + 40
        while time.time() < end and not (os.path.exists(starts) and len(read(starts).split()) >= 2):
            time.sleep(0.2)
        assert os.path.exists(starts), read(base, "log")
        assert read(starts).split() == ["offen", "fertig"], \
            f"erst die Aktion zu Ende, dann der Neustart: {read(starts).split()}\n{read(base, 'log')}"
    finally:
        if proc:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        shutil.rmtree(base)
    print("Dashboard-Neustart wartet auf Aktionen: ok")


def main():
    root = tempfile.mkdtemp(prefix="gsroot-")
    try:
        env = dict(os.environ, STACK_ROOT=root, GS_HOME=REPO, GS_DASHBOARD_DIR=os.path.join(root, "dash"),
                   GAMEDATA_ROOT="/mnt/cache/appdata", GS_NO_DOCKER="1", GS_OFFLINE="1")
        test_generator(root, env)
        test_self_passwd(root, env)
        test_watcher_logic()
        test_minecraft(root, env)
        test_beamng(root, env)
        test_access(root, env)
        test_vps(root, env)
        test_template_admin(root, env)
        test_ram(root, env)
        test_mc_query()
        test_workshop(root, env)
        test_user_sh()
        test_game_sh(root)
        test_entrypoint()
        print("Alle Tests bestanden")
    finally:
        shutil.rmtree(root)


if __name__ == "__main__":
    main()

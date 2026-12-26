"""Gemeinsame Hilfsfunktionen für gs.py und watcher.py."""
import json
import os
import re
import tempfile

SAFE_TEXT_RE = re.compile(r"[^A-Za-z0-9 _.:()+/-]")


def parse_env_value(raw):
    """Wert einer .env-Zeile so lesen, wie docker compose es tut (Anführungszeichen, Kommentare)."""
    raw = raw.strip()
    if raw[:1] in ("'", '"'):
        quote = raw[0]
        end = raw.find(quote, 1)
        return raw[1:end] if end > 0 else raw[1:]
    m = re.search(r"\s#", raw)
    if m:
        raw = raw[:m.start()]
    return raw.strip()


def parse_env_lines(lines):
    env = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        k, v = line.split("=", 1)
        env[k.strip()] = parse_env_value(v)
    return env


def read_env(path):
    try:
        with open(path, encoding="utf-8") as f:
            return parse_env_lines(f)
    except FileNotFoundError:
        return {}


def write_file(path, content, mode=0o644):
    """Atomar schreiben; die Datei hat von Anfang an den Zielmodus."""
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix="." + os.path.basename(path) + ".")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def safe_text(value, limit=48):
    """Text aus fremden Quellen (Spielserver, .env) für die HTML-Anzeige im Dashboard entschärfen."""
    s = SAFE_TEXT_RE.sub("", str(value))[:limit].strip()
    return s or "-"


# Garry's Mod: Der Server meldet beim Start, welche Maps er wirklich hat (gameserver_stack_maps.lua).
# Die Meldung kommt vom Spielserver, auf dem Addons laufen: fremder Text, deshalb streng geprüft.
MAP_FILE_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
WSID_RE = re.compile(r"[0-9]{1,20}")
MAPS_MAX = 3000


def _map_list(value):
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else []
    return sorted({m for m in items if isinstance(m, str) and MAP_FILE_RE.fullmatch(m)})[:MAPS_MAX]


def clean_map_report(text):
    """Meldung des Servers prüfen, oder None. all: alle Maps, workshop: die aus dem Workshop,
    addons: {Addon-ID: Maps}, mounted: IDs aller geladenen Addons (auch der ohne Maps)."""
    try:
        raw = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    addons = {}
    src = raw.get("addons")
    for wsid, maps in (src.items() if isinstance(src, dict) else []):
        maps = _map_list(maps)
        if isinstance(wsid, str) and WSID_RE.fullmatch(wsid) and maps and len(addons) < MAPS_MAX:
            addons[wsid] = maps
    src = raw.get("mounted")
    src = src.values() if isinstance(src, dict) else src if isinstance(src, list) else []
    mounted = sorted({str(i) for i in src if isinstance(i, (str, int)) and WSID_RE.fullmatch(str(i))})[:5 * MAPS_MAX]
    return {"all": _map_list(raw.get("all")), "workshop": _map_list(raw.get("workshop")), "addons": addons,
            "mounted": mounted}


def merge_map_report(old, new):
    """Neue Meldung übernehmen. Welche Maps in welchem Addon stecken, bleibt auch für Addons gemerkt,
    die gerade nicht geladen sind (für ausgeschaltete Sammlungen)."""
    addons = dict((old or {}).get("addons") or {})
    addons.update(new["addons"])
    for wsid in list(addons)[:-MAPS_MAX]:
        del addons[wsid]
    mounted = sorted(set((old or {}).get("mounted") or []) | set(new["mounted"]))[:5 * MAPS_MAX]
    return {"all": new["all"], "workshop": new["workshop"], "addons": addons, "mounted": mounted}


def load_map_report(path):
    """Gespeicherter Stand (stacks/<name>/maps.json), erneut geprüft, oder None."""
    try:
        with open(path, encoding="utf-8") as f:
            return clean_map_report(f.read())
    except OSError:
        return None

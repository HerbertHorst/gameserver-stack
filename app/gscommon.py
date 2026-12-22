"""Gemeinsame Hilfsfunktionen für gs.py und watcher.py."""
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

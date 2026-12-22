"""VPS-Verbindung: WireGuard-Schlüssel, Einrichtungs-Befehl für den VPS und die Anzeige im Dashboard.

Reine Funktionen ohne Zugriff auf den Projektordner. gs.py und watcher.py benutzen sie."""
import base64
import gzip
import html
import ipaddress
import re
import secrets

MARK = "# gameserver-stack: erzeugt im Dashboard (VPS verbinden)"
DOMAIN_RE = re.compile(r"(?=.{4,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}")
DASHBOARD_MODES = {"sslip": "Über sslip.io", "domain": "Eigene Domain", "aus": "Nur im Heimnetz"}
# Beschriftung der Standard-Bereiche in der Firewall-Liste
RANGE_NAMES = {"7777-7799/udp": "ARK", "8766-8775/udp": "The Forest", "25565-25574/tcp": "Minecraft",
               "27015-27050/udp": "Steam-Abfrage, Garry's Mod", "30814-30823/tcp": "BeamNG.drive",
               "30814-30823/udp": "BeamNG.drive"}

# ------------------------------------------------------------------ Schlüssel (X25519, RFC 7748)
_P = 2 ** 255 - 19
_A24 = 121665


def x25519(k, u):
    k = bytearray(k)
    k[0] &= 248
    k[31] &= 127
    k[31] |= 64
    n = int.from_bytes(k, "little")
    x1 = int.from_bytes(u, "little") & ((1 << 255) - 1)
    x2, z2, x3, z3, swap = 1, 0, x1, 1, 0
    for t in reversed(range(255)):
        bit = (n >> t) & 1
        if swap ^ bit:
            x2, x3, z2, z3 = x3, x2, z3, z2
        swap = bit
        a, b = (x2 + z2) % _P, (x2 - z2) % _P
        aa, bb = a * a % _P, b * b % _P
        e = (aa - bb) % _P
        c, d = (x3 + z3) % _P, (x3 - z3) % _P
        da, cb = d * a % _P, c * b % _P
        x3, z3 = (da + cb) ** 2 % _P, x1 * (da - cb) ** 2 % _P
        x2, z2 = aa * bb % _P, e * (aa + _A24 * e) % _P
    if swap:
        x2, z2 = x3, z3
    return (x2 * pow(z2, _P - 2, _P) % _P).to_bytes(32, "little")


def genkey():
    """Privater Schlüssel wie bei 'wg genkey'."""
    k = bytearray(secrets.token_bytes(32))
    k[0] &= 248
    k[31] = (k[31] & 127) | 64
    return base64.b64encode(bytes(k)).decode()


def valid_key(s):
    try:
        return isinstance(s, str) and len(base64.b64decode(s, validate=True)) == 32 and len(s) == 44
    except ValueError:
        return False


def pubkey(private_b64):
    """Öffentlicher Schlüssel wie bei 'wg pubkey'."""
    if not valid_key(private_b64):
        raise ValueError("ungültiger WireGuard-Schlüssel")
    return base64.b64encode(x25519(base64.b64decode(private_b64), (9).to_bytes(32, "little"))).decode()


# ------------------------------------------------------------------ Eingaben
def parse_vps_ip(value):
    try:
        ip = ipaddress.IPv4Address(str(value).strip())
    except ValueError:
        raise ValueError(f"'{value}' ist keine IPv4-Adresse wie 203.0.113.10") from None
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local:
        raise ValueError(f"{ip} kann nicht die Adresse des VPS sein")
    return str(ip)


def sslip_domain(ip):
    return ip.replace(".", "-") + ".sslip.io"


def dashboard_domain(mode, domain, ip):
    if mode == "sslip":
        return sslip_domain(ip)
    if mode == "aus":
        return ""
    if mode != "domain":
        raise ValueError("Unbekannte Auswahl für das Dashboard")
    domain = (domain or "").strip().lower().rstrip(".")
    if not DOMAIN_RE.fullmatch(domain):
        raise ValueError("Für 'Eigene Domain' bitte einen Namen wie spiele.example.de eintragen")
    return domain


# ------------------------------------------------------------------ Konfigurationen
def parse_wg_conf(text):
    """Die für die VPS-Verbindung wichtigen Werte aus einer wg0.conf."""
    vals = {"ours": text.startswith(MARK)}
    section = ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("["):
            section = s.lower()
            continue
        m = re.match(r"(\w+)\s*=\s*(.*?)\s*$", s)
        if not m:
            continue
        k, v = m.group(1).lower(), m.group(2)
        if section == "[interface]" and k == "privatekey":
            vals["private_key"] = v
        elif section == "[peer]" and k in ("publickey", "endpoint"):
            vals.setdefault(k, v)
    ep = re.fullmatch(r"(\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})", vals.get("endpoint", ""))
    if ep:
        vals["ip"], vals["port"] = ep.group(1), int(ep.group(2))
    return vals


def client_conf(private_key, tunnel_ip, vps_tunnel_ip, vps_public_key, ip, port):
    """wg0.conf für das Gateway auf Unraid."""
    return "\n".join([
        MARK,
        "# Neu erzeugen statt von Hand ändern: Dashboard, Verwaltung, VPS verbinden.",
        "[Interface]",
        f"Address = {tunnel_ip}/32",
        f"PrivateKey = {private_key}",
        "PostUp = sh /config/forward/forward.sh up",
        "PostDown = sh /config/forward/forward.sh down",
        "",
        "[Peer]",
        "# VPS",
        f"PublicKey = {vps_public_key}",
        f"Endpoint = {ip}:{port}",
        f"AllowedIPs = {vps_tunnel_ip}/32",
        "PersistentKeepalive = 25",
    ]) + "\n"


def server_conf(private_key, vps_tunnel_ip, port, client_public_key, tunnel_ip):
    """wg0.conf für den VPS."""
    return "\n".join([
        MARK,
        "[Interface]",
        f"Address = {vps_tunnel_ip}/32",
        f"ListenPort = {port}",
        f"PrivateKey = {private_key}",
        "# Die Weiterleitungen startet gs-forward.service, nicht PostUp: Ubuntu sperrt per AppArmor,",
        "# was wg-quick an eigenen Skripten aufrufen darf.",
        "",
        "[Peer]",
        "# Unraid (gameserver-stack)",
        f"PublicKey = {client_public_key}",
        f"AllowedIPs = {tunnel_ip}/32",
    ]) + "\n"


FORWARD_UNIT = "\n".join([
    MARK,
    "[Unit]",
    "Description=gameserver-stack: Weiterleitungen in den WireGuard-Tunnel",
    "Requires=wg-quick@wg0.service",
    "After=wg-quick@wg0.service",
    "PartOf=wg-quick@wg0.service",
    "",
    "[Service]",
    "Type=oneshot",
    "RemainAfterExit=yes",
    "ExecStart=/etc/wireguard/gs-forward.sh up",
    "ExecStop=/etc/wireguard/gs-forward.sh down",
    "",
    "[Install]",
    "WantedBy=wg-quick@wg0.service",
]) + "\n"


def caddyfile(domain, tunnel_ip):
    return "\n".join([
        MARK,
        f"{domain} {{",
        "\t# Diesen Endpunkt bietet das Dashboard ohne Anmeldung an, er kostet viel Rechenzeit.",
        "\t@hash path */PasswordHash",
        "\trespond @hash 403",
        f"\treverse_proxy {tunnel_ip}:1337 {{",
        "\t\tflush_interval -1",
        "\t}",
        "}",
    ]) + "\n"


def firewall_rules(public_ports, port, domain):
    """(Protokoll, Ports, Zweck) für die Firewall beim Anbieter des VPS."""
    rules = [("TCP", "22", "SSH"), ("UDP", str(port), "WireGuard")]
    if domain:
        rules += [("TCP", "80", "Zertifikat fürs Dashboard"), ("TCP", "443", "Dashboard (HTTPS)")]
    for spec in public_ports:
        ports, proto = spec.split("/")
        rules.append((proto.upper(), ports, RANGE_NAMES.get(spec, "Spiele")))
    return rules


def firewall_text(rules, indent="  "):
    return "\n".join(f"{indent}{p:<4} {ports:<12} {what}" for p, ports, what in rules)


# ------------------------------------------------------------------ Einrichtungs-Skript für den VPS
SETUP_TEMPLATE = r"""#!/bin/bash
# gameserver-stack: richtet diesen VPS ein (WireGuard, Weiterleitungen, HTTPS fürs Dashboard).
# Erzeugt im Dashboard unter Verwaltung, VPS-Verbindung. Darf beliebig oft laufen.
main() {
  local PORT=@@PORT@@ DOMAIN='@@DOMAIN@@' LOG=/var/log/gameserver-stack.log
  local ts end t=0 code=
  ts=$(date +%Y%m%d-%H%M%S)
  say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
  fail() { printf '\033[1;31mFEHLER: %s\033[0m (Details: %s)\n' "$*" "$LOG" >&2; exit 1; }
  run() { "$@" >>"$LOG" 2>&1; }
  bak() { if [ -f "$1" ] && ! grep -q gameserver-stack "$1"; then cp -a "$1" "$1.vorher-$ts" && echo "Gesichert: $1.vorher-$ts"; fi; }
  [ "$(id -u)" = 0 ] || fail "Bitte als root ausführen (vorher sudo -i)."
  command -v apt-get >/dev/null || fail "Nur für Ubuntu oder Debian."
  export DEBIAN_FRONTEND=noninteractive
  local apt=(apt-get -yq -o DPkg::Lock::Timeout=600 -o Dpkg::Options::=--force-confold)
  echo "== $(date)" >>"$LOG"

  say "1/4 Pakete installieren"
  # Kleine VPS (unter 1 GB RAM, ohne Swap) werden bei apt sonst quälend langsam.
  if [ -z "$(swapon --noheadings 2>/dev/null)" ] && [ "$(awk '/MemTotal/ {print $2}' /proc/meminfo)" -lt 1000000 ] \
     && [ ! -e /swapfile ] && [ "$(df -Pk / | awk 'NR==2 {print $4}')" -gt 3000000 ]; then
    echo "Wenig Arbeitsspeicher: lege 1 GB Auslagerungsdatei /swapfile an"
    if (fallocate -l 1G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=1024) >>"$LOG" 2>&1 \
       && chmod 600 /swapfile && run mkswap /swapfile && run swapon /swapfile; then
      grep -qs '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
    else
      rm -f /swapfile
    fi
  fi
  run "${apt[@]}" update || fail "apt-get update fehlgeschlagen"
  run "${apt[@]}" install wireguard-tools iptables curl ${DOMAIN:+"caddy"} || fail "Installation fehlgeschlagen"

  say "2/4 WireGuard und Weiterleitungen"
  run systemctl stop gs-forward
  if ip link show wg0 >/dev/null 2>&1; then run systemctl stop wg-quick@wg0; run wg-quick down wg0; fi
  install -d -m 700 /etc/wireguard
  bak /etc/wireguard/wg0.conf
  bak /etc/wireguard/gs-forward.sh
  umask 077
  cat >/etc/wireguard/gs-forward.sh <<'GS_EOF_FORWARD'
@@FORWARD@@GS_EOF_FORWARD
  cat >/etc/wireguard/wg0.conf <<'GS_EOF_WG'
@@WGCONF@@GS_EOF_WG
  umask 022
  chmod 700 /etc/wireguard/gs-forward.sh
  cat >/etc/systemd/system/gs-forward.service <<'GS_EOF_UNIT'
@@UNIT@@GS_EOF_UNIT
  run systemctl daemon-reload
  echo 'net.ipv4.ip_forward = 1' >/etc/sysctl.d/99-gameserver-stack.conf
  run sysctl -p /etc/sysctl.d/99-gameserver-stack.conf
  if ufw status 2>/dev/null | grep -q 'Status: active'; then
    run ufw allow "$PORT/udp"
    if [ -n "$DOMAIN" ]; then run ufw allow 80/tcp; run ufw allow 443/tcp; fi
  fi
  run systemctl enable wg-quick@wg0 gs-forward
  run systemctl restart wg-quick@wg0 || fail "WireGuard startet nicht (journalctl -u wg-quick@wg0)"
  run systemctl restart gs-forward || fail "Weiterleitungen starten nicht (journalctl -u gs-forward)"

  say "3/4 Warte auf Unraid (bis zu 2 Minuten)"
  end=$((SECONDS + 120))
  while [ "$SECONDS" -lt "$end" ]; do
    t=$(wg show wg0 latest-handshakes | awk '{print $2; exit}')
    [ "${t:-0}" -gt 0 ] && break
    sleep 2
  done

  say "4/4 Dashboard per HTTPS"
  if [ -n "$DOMAIN" ]; then
    bak /etc/caddy/Caddyfile
    cat >/etc/caddy/Caddyfile <<'GS_EOF_CADDY'
@@CADDY@@GS_EOF_CADDY
    run systemctl enable caddy
    run systemctl restart caddy || fail "Caddy startet nicht (journalctl -u caddy)"
    end=$((SECONDS + 120))
    while [ "${t:-0}" -gt 0 ] && [ "$SECONDS" -lt "$end" ]; do
      code=$(curl -so /dev/null -w '%{http_code}' -m 5 "https://$DOMAIN/")
      [ "$code" = 200 ] && break
      sleep 3
    done
  else
    echo "Übersprungen, das Dashboard bleibt im Heimnetz."
    if grep -qs gameserver-stack /etc/caddy/Caddyfile; then run systemctl disable --now caddy; fi
  fi

  say "Ergebnis"
  if [ "${t:-0}" -gt 0 ]; then
    echo "OK    Tunnel zu Unraid steht"
  else
    echo "FEHLT Kein Kontakt zu Unraid. Meist fehlt die Firewall-Regel UDP $PORT. Unraid versucht es weiter."
  fi
  if [ "$code" = 200 ]; then
    echo "OK    Dashboard: https://$DOMAIN"
  elif [ -n "$DOMAIN" ]; then
    echo "FEHLT https://$DOMAIN geht noch nicht. Tunnel und TCP 80 und 443 in der Firewall prüfen."
    echo "      Caddy holt das Zertifikat von selbst, sobald alles frei ist."
  fi
  echo
  echo "Firewall beim VPS-Anbieter (IONOS: Netzwerk, Firewall-Richtlinien), eingehend erlauben:"
  cat <<'GS_EOF_FW'
@@FIREWALL@@GS_EOF_FW
  [ ! -f /var/run/reboot-required ] || echo "Hinweis: Ubuntu möchte neu starten (reboot), danach läuft alles von selbst."
}
main "$@"
"""


def _check_literal(value, pattern, what):
    if not re.fullmatch(pattern, str(value)):
        raise ValueError(f"ungültiger Wert für {what}: {value!r}")
    return str(value)


def setup_script(*, forward_sh, wg_conf, port, domain, tunnel_ip, firewall):
    """Vollständiges Skript für den VPS. Alle Werte, die im Skript landen, sind vorher geprüft."""
    _check_literal(port, r"\d{1,5}", "Port")
    _check_literal(tunnel_ip, r"\d{1,3}(?:\.\d{1,3}){3}", "Tunnel-IP")
    if domain:
        _check_literal(domain, DOMAIN_RE.pattern, "Domain")
    for block in (forward_sh, wg_conf, firewall):
        if any(line.startswith("GS_EOF_") for line in block.splitlines()):
            raise ValueError("ungültiger Inhalt")
    # Kommentare des Weiterleitungs-Skripts kosten im Befehl nur Platz (ausführlich: gs vps-rules).
    # Die Markierung bleibt, sonst sichert ein zweiter Lauf die eigene Datei als fremde.
    lines = [line for line in forward_sh.splitlines(keepends=True) if not re.match(r"\s*#(?!!)", line)]
    forward_sh = "".join(lines[:1] + [MARK + "\n"] + lines[1:])
    rep = {"@@PORT@@": str(port), "@@DOMAIN@@": domain,
           "@@FORWARD@@": forward_sh, "@@WGCONF@@": wg_conf, "@@UNIT@@": FORWARD_UNIT,
           "@@CADDY@@": caddyfile(domain, tunnel_ip) if domain else "",
           "@@FIREWALL@@": firewall.rstrip("\n") + "\n"}
    return re.sub(r"@@[A-Z]+@@", lambda m: rep[m.group(0)], SETUP_TEMPLATE)


def one_liner(script):
    """Befehl zum Einfügen ins SSH-Fenster. Das Skript steckt komprimiert darin; weil alles in main()
    steht, führt bash ein abgeschnittenes Einfügen gar nicht erst aus. Das Leerzeichen am Anfang hält
    den Befehl (mit privatem Schlüssel) aus der Bash-Historie."""
    packed = base64.b64encode(gzip.compress(script.encode(), compresslevel=9, mtime=0)).decode()
    return f" bash <(echo '{packed}' | base64 -d | gunzip)"


def unpack(command):
    """Gegenstück zu one_liner, für Tests und 'gs vps-command --script'."""
    m = re.search(r"echo '([A-Za-z0-9+/=]+)'", command)
    return gzip.decompress(base64.b64decode(m.group(1))).decode()


# ------------------------------------------------------------------ Anzeige im Dashboard
def status_html(info, tunnel_text, connected, manual=False):
    """Inhalt der Karte VPS-Verbindung. info: Inhalt von generated/vps/command.json oder None,
    manual: es gibt eine wg0.conf, die nicht über das Dashboard entstanden ist.
    Die Kachel nimmt eine ganze Zeile ein (Klasse gs-wide, siehe THEME_CSS in gs.py)."""
    e = html.escape
    box = '<div style="max-width:60em;margin:0 auto">{}</div>'
    if not info and manual:
        return box.format(
            f"<strong>Tunnel: {e(tunnel_text)}</strong><br/>Die Verbindung wurde von Hand eingerichtet "
            "(z.B. mit Version 1). <em>VPS verbinden</em> mit Haken bei <em>Neue Schlüssel erzeugen</em> "
            "ersetzt sie durch eine, die ein einziger Befehl auf dem VPS einrichtet.")
    if not info:
        return box.format(
            "<strong>Noch nicht eingerichtet.</strong><br/>Auf <em>VPS verbinden</em> klicken und die "
            "IP-Adresse deines VPS eintragen. Danach steht hier der Befehl für den VPS.")
    url = info.get("url") or ""
    link = f'<a href="{e(url)}" target="_blank" rel="noopener">{e(url)}</a>' if url else "aus (nur im Heimnetz)"
    rules = ", ".join(f"{p} {ports}" for p, ports, _ in info.get("firewall") or [])
    return box.format("".join([
        f"<strong>Tunnel: {e(tunnel_text)}</strong><br/>",
        f"VPS {e(info.get('endpoint', '-'))} · Dashboard im Internet: {link}",
        f"<details{'' if connected else ' open'} style=\"margin-top:.5em\">",
        f"<summary>Befehl für den VPS (Stand {e(info.get('since', '-'))})</summary>",
        "<small>Ins Feld klicken markiert alles. Kopieren, per SSH als root auf dem VPS einfügen, Enter. ",
        "Der Befehl enthält einen privaten Schlüssel, nicht weitergeben.</small><br/>",
        '<textarea readonly rows="6" spellcheck="false" onclick="this.select()" '
        'style="width:100%;box-sizing:border-box;font-family:monospace;font-size:11px;word-break:break-all">',
        e(info.get("command", "")), "</textarea>",
        f"<small>Firewall beim VPS-Anbieter, eingehend: {e(rules)}</small></details>",
    ]))

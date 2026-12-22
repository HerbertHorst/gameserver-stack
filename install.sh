#!/bin/bash
# gameserver-stack für Unraid: legt die Vorlage im Docker-Reiter an. Danach geht alles im Dashboard.
# Aufruf im Unraid-Terminal (oben rechts das Symbol >_):
#   curl -fsSL https://raw.githubusercontent.com/HerbertHorst/gameserver-stack/main/install.sh | bash
# Eine vorhandene Vorlage bleibt unangetastet. Ersetzen mit: ... | bash -s -- --neu
set -euo pipefail
URL="https://raw.githubusercontent.com/HerbertHorst/gameserver-stack/main/unraid/gameserver-stack.xml"
DIR=/boot/config/plugins/dockerMan/templates-user
DEST="$DIR/my-gameserver-stack.xml"

say() { printf '%s\n' "$*"; }
fail() { printf 'FEHLER: %s\n' "$*" >&2; exit 1; }

[ -d /boot/config/plugins/dockerMan ] || fail "Das sieht nicht nach Unraid aus (/boot/config/plugins/dockerMan fehlt)."
command -v docker >/dev/null || fail "Docker läuft nicht. In Unraid unter Settings, Docker einschalten."

if [ -f "$DEST" ] && [ "${1:-}" != "--neu" ]; then
  say "Die Vorlage gibt es schon: $DEST"
  say "Darin stehen deine Einstellungen, sie bleibt deshalb unverändert."
  say "Zum Ersetzen: curl -fsSL https://raw.githubusercontent.com/HerbertHorst/gameserver-stack/main/install.sh | bash -s -- --neu"
  exit 0
fi

tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
curl -fsSL "$URL" -o "$tmp" || fail "Download fehlgeschlagen. Ist das Repository öffentlich und der Server online?"
grep -q '<Container' "$tmp" || fail "Die heruntergeladene Datei ist keine Unraid-Vorlage."

# Mit Cache-Pool landen die Spieldaten direkt dort. Das spart CPU gegenüber dem Umweg über /mnt/user.
if [ -d /mnt/cache/appdata ]; then
  sed -i '/Target="GAMEDATA_ROOT"/ s#/mnt/user/appdata#/mnt/cache/appdata#g' "$tmp"
  data=/mnt/cache/appdata
else
  data=/mnt/user/appdata
fi

mkdir -p "$DIR"
if [ -f "$DEST" ]; then
  cp "$DEST" "$DEST.bak"
  say "Bisherige Vorlage gesichert: $DEST.bak"
fi
cp "$tmp" "$DEST"

ip=$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") {print $(i + 1); exit}}')
busy=$(docker ps --format '{{.Names}} {{.Ports}}' | awk '/:1337->/ {print $1}' | grep -vx gameserver-stack || true)

say ""
say "Vorlage angelegt. Spieldaten landen unter $data/<servername>."
if [ -n "$busy" ]; then
  say ""
  say "ACHTUNG: Port 1337 ist belegt von: $busy"
  say "Läuft noch Version 1? Dann vorher: cd /mnt/user/appdata/gameserver-stack && ./gs down"
fi
say ""
say "So geht es weiter:"
say "  1. Im Unraid-Menü Docker öffnen, ganz unten auf Add Container klicken."
say "  2. Oben bei Template unter User templates 'gameserver-stack' wählen."
say "  3. Admin-Name und Admin-Passwort (mindestens 10 Zeichen) eintragen, dann Apply."
say "  4. Dashboard öffnen: http://${ip:-<unraid-ip>}:1337 und mit diesem Admin anmelden."
say "  5. Im Dashboard unter Verwaltung auf 'VPS verbinden' klicken."

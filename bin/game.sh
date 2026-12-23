#!/bin/bash
# Wird von den Dashboard-Knöpfen und von "gs" aufgerufen:
#   game.sh start|stop|restart|status <spiel>
#   game.sh setenv <spiel> <KEY> <WERT>
#   game.sh settings <spiel> spieler|leitung KEY=WERT ...
#   game.sh ram <spiel> <GB>   (RAM-Grenze, 0 = keine; nur Admins)
#   game.sh whitelist <spiel> add|remove|list [minecraft-name]
#   game.sh workshop <spiel> list|add|on|off|remove|set ...   (Garry's Mod, im Dashboard nur Admins)
#   game.sh gateway restart
set -euo pipefail
ROOT="${STACK_ROOT:?STACK_ROOT fehlt}"
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# Compose ohne die Umgebung des Steuer-Containers, sonst überschreibt sie Werte aus der .env
clean() { env -i PATH="$PATH" HOME=/root "$@"; }
PYBIN="${GS_PYTHON:-${GS_HOME:-/opt/gs}/venv/bin/python}"; GSPY="${GS_HOME:-/opt/gs}/app/gs.py"
core() { clean docker compose -p gameserver-stack --env-file "$ROOT/generated/core.env" -f /opt/gs/core/docker-compose.yml "$@"; }

cmd="${1:-}"; name="${2:-}"

if [ "$cmd" = "gateway" ]; then
  [ "$name" = "restart" ] || { echo "Aufruf: game.sh gateway restart"; exit 1; }
  core restart gateway
  echo "Gateway neu gestartet."
  exit 0
fi

[[ "$name" =~ ^[a-z0-9][a-z0-9_-]{0,30}$ ]] || { echo "Ungültiger Name: $name"; exit 1; }
STACK="$ROOT/stacks/$name"
[ -f "$STACK/docker-compose.yml" ] || { echo "Spiel $name nicht gefunden"; exit 1; }
dc() { clean docker compose -f "$STACK/docker-compose.yml" "$@"; }
is_running() { [ "$(docker inspect -f '{{.State.Running}}' "$name" 2>/dev/null || echo false)" = "true" ]; }

# Nur eine Aktion pro Spiel gleichzeitig (zwei Freunde klicken Start und Map-Wechsel)
mkdir -p "$ROOT/generated/locks"
exec 9>"$ROOT/generated/locks/$name"
flock -w 600 9 || { echo "Für $name läuft gerade eine andere Aktion. Bitte gleich nochmal versuchen."; exit 1; }

case "$cmd" in
  start)
    if grep -Eq '^SRV_ADMIN_PWD=("|'"'"')?changeme' "$STACK/.env"; then
      echo "SRV_ADMIN_PWD in stacks/$name/.env ist noch 'changeme'. Bitte zuerst ändern."; exit 1
    fi
    # Lizenz akzeptiert (z.B. Minecraft-EULA), Pflichtwerte gesetzt (z.B. BeamMP-Schlüssel)
    "$PYBIN" "$GSPY" precheck "$name" 2>&1 || exit 1
    if is_running; then echo "$name läuft schon."; exit 0; fi
    if [ -f "$ROOT/wireguard/wg0.conf" ] && [ -f "$ROOT/generated/core.env" ]; then
      core up -d gateway >/dev/null 2>&1 || echo "Warnung: Gateway läuft nicht"
    fi
    dc up -d
    echo "$name gestartet. Der erste Start kann lange dauern (Download des Servers)."
    ;;
  stop)
    dc stop
    echo "$name gestoppt."
    ;;
  restart)
    "$PYBIN" "$GSPY" precheck "$name" 2>&1 || exit 1
    # Neues Image holen (Startskripte, Java). Das Spiel selbst aktualisiert das Image bei jedem Start.
    dc pull -q 2>&1 || echo "Hinweis: Das Image ließ sich nicht aktualisieren (kein Internet?), es bleibt beim bisherigen."
    dc stop
    dc up -d
    echo "$name neu gestartet, dabei auf Updates für Image und Spiel geprüft."
    ;;
  status)
    docker ps -a --filter "name=^${name}$" --format 'Status: {{.Status}}'
    ;;
  setenv)
    # Prüfung (erlaubte Werte, Muster) und Schreiben übernimmt gs.py anhand von games.yml
    "$PYBIN" "$GSPY" set-setting -- "$name" "${3:-}" "${4-}"
    if is_running; then
      dc up -d
      echo "$name wurde neu gestartet, damit die Änderung wirkt."
    else
      dc up -d --no-start
      echo "Wird beim nächsten Start aktiv."
    fi
    ;;
  settings)
    # Formular aus dem Dashboard: game.sh settings <spiel> spieler|leitung KEY=WERT ...
    rc=0
    "$PYBIN" "$GSPY" set-settings -- "$name" "${3:-}" "${@:4}" 2>&1 || rc=$?
    [ "$rc" -eq 3 ] && exit 0
    [ "$rc" -eq 0 ] || exit "$rc"
    if is_running; then
      # neu erzeugen, nicht nur neu starten: manche Werte stehen in Dateien, die der Start übernimmt
      dc up -d --force-recreate
      echo "$name wurde neu gestartet, damit die Änderungen wirken."
    else
      dc up -d --no-start
      echo "Wird beim nächsten Start aktiv."
    fi
    ;;
  ram)
    # RAM-Grenze aus dem Dashboard (nur Admins): game.sh ram <spiel> <GB>
    rc=0
    "$PYBIN" "$GSPY" set-ram -- "$name" "${3:-}" 2>&1 || rc=$?
    [ "$rc" -eq 3 ] && exit 0
    [ "$rc" -eq 0 ] || exit "$rc"
    if is_running; then
      dc up -d
      echo "$name wurde neu gestartet, damit die neue Grenze gilt."
    else
      dc up -d --no-start
      echo "Gilt ab dem nächsten Start."
    fi
    ;;
  whitelist)
    # Nicht über clean(): die Namensprüfung bei Mojang braucht die normale Umgebung (z.B. Proxy)
    "$PYBIN" "$GSPY" whitelist "$name" "${3:-}" ${4:+"$4"}
    ;;
  workshop)
    # Nicht über clean(): die Abfrage beim Steam Workshop braucht die normale Umgebung (z.B. Proxy)
    rc=0
    "$PYBIN" "$GSPY" workshop -- "$name" "${@:3}" 2>&1 || rc=$?
    [ "$rc" -eq 3 ] && exit 0
    [ "$rc" -eq 0 ] || exit "$rc"
    case "${3:-}" in list) exit 0 ;; esac
    if is_running; then
      dc up -d --force-recreate
      echo "$name wurde neu gestartet und lädt die Workshop-Inhalte."
    else
      echo "Gilt ab dem nächsten Start. Der erste Start danach dauert länger (Download)."
    fi
    ;;
  *) echo "Unbekannter Befehl: $cmd"; exit 1 ;;
esac

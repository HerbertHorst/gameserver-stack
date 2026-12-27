#!/bin/bash
# Start des Steuer-Containers: Bootstrap, Watcher und OliveTin. Beim Stoppen löst sich der
# Container vom Spiele-Netz, damit er auch startet, wenn Unraid das Netz beim Booten löscht.
set -u
PY=/opt/gs/venv/bin/python
APP=/opt/gs/app/gs.py
log() { echo "[gs] $*"; }
fatal() { log "FEHLER: $*"; sleep 60; exit 1; }

[ -n "${STACK_ROOT:-}" ] && [ -d "$STACK_ROOT" ] \
  || fatal "STACK_ROOT='${STACK_ROOT:-}' ist nicht eingebunden. Containerpfad und Hostpfad des Projektordners müssen gleich sein."
[ -S /var/run/docker.sock ] || fatal "/var/run/docker.sock ist nicht eingebunden."
export GS_DASHBOARD_DIR="${GS_DASHBOARD_DIR:-${STACK_ROOT%/}/generated/dashboard}"
mkdir -p "$GS_DASHBOARD_DIR"

"$PY" "$APP" bootstrap
rc=$?
# Das Admin-Passwort aus dem Unraid-Template braucht nur der Bootstrap, nicht Dashboard und Watcher.
unset GS_ADMIN_PASSWORD
[ $rc -eq 3 ] && fatal "Projektordner falsch eingebunden (siehe oben)."
[ $rc -ne 0 ] && log "WARNUNG: Bootstrap mit Fehlern beendet (siehe oben)."

CFG="$GS_DASHBOARD_DIR/config.yaml"
head -n 1 "$CFG" 2>/dev/null | grep -q '^# gameserver-stack: generiert' \
  || fatal "Keine erzeugte Dashboard-Konfiguration in $CFG. Das Dashboard startet nicht. Fehler in games.yml beheben."
rm -f "$GS_DASHBOARD_DIR/.gs-restart"

(
  while true; do
    "$PY" -u /opt/gs/app/watcher.py
    echo "[watcher] beendet, Neustart in 10 s"
    sleep 10
  done
) &
WATCHER=$!

OT=
start_ot() { /usr/bin/OliveTin -configdir "$GS_DASHBOARD_DIR" & OT=$!; }
stop_ot() { kill -TERM "$OT" 2>/dev/null; wait "$OT" 2>/dev/null; }
# Aktionen sind Kindprozesse von OliveTin. Endet es vorher, reißt ihre Ausgabe ab, und docker compose bricht
# mittendrin ab: der Spielserver ist dann angelegt, aber nicht gestartet. Deshalb warten, bis 3 s lang keine
# Aktion läuft (so kommt auch ihre Antwort noch an), höchstens aber ACTION_WAIT Sekunden.
ACTION_WAIT=900
wait_actions() {
  local end=$((SECONDS + ACTION_WAIT)) quiet=0
  while [ "$quiet" -lt 3 ]; do
    if [ "$SECONDS" -ge "$end" ]; then
      log "WARNUNG: Nach $ACTION_WAIT s läuft noch eine Aktion, das Dashboard startet trotzdem neu"
      return
    fi
    sleep 1
    if pgrep -P "$OT" >/dev/null; then quiet=0; else quiet=$((quiet + 1)); fi
  done
}
shutdown() {
  log "Container wird gestoppt"
  "$PY" "$APP" disconnect-self
  stop_ot
  kill -TERM "$WATCHER" 2>/dev/null
  pkill -TERM -f /opt/gs/app/watcher.py 2>/dev/null
  exit 0
}
trap shutdown TERM INT

"$PY" "$APP" purge-sessions   # Anmeldungen auf 30 Tage begrenzen, abgelaufene entfernen
start_ot
while true; do
  if [ -f "$GS_DASHBOARD_DIR/.gs-restart" ]; then
    wait_actions
    log "Dashboard wird neu gestartet"
    stop_ot
    "$PY" "$APP" purge-sessions
    start_ot
  elif ! kill -0 "$OT" 2>/dev/null; then
    log "OliveTin ist beendet, Neustart in 5 s"
    sleep 5
    start_ot
  fi
  sleep 2 &
  wait $!
done

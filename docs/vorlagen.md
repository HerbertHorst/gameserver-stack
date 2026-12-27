# Eigene Spiel-Vorlage

[← Zur Übersicht](../README.md)

## Eigene Spiel-Vorlage

Ordner `custom-templates/<vorlage>/` im Projektordner mit drei Dateien anlegen, am besten `templates/garrysmod` aus diesem Repository kopieren:

- `docker-compose.yml`: Dienst `game` mit `container_name: ${STACK_NAME}`, `restart: "no"`, Netz `gs_games` mit `ipv4_address: ${GAME_IP}` und Label `gs.game`.
- `.env`: Variablen des Images. Platzhalter `__NAME__`, `__IP__` und `__DATAROOT__` werden beim Anlegen ersetzt, jedes `__RANDOM__` durch ein zufälliges Passwort.
- `game.yml`:
  - `title`, `ports` und `query` (`type` `a2s` für Steam-Spiele, `minecraft`, `tcpconn` (zählt offene TCP-Verbindungen, für Spiele ohne Statusabfrage) oder `none`, dazu `port`).
  - Ports können Variablen aus der `.env` enthalten, z.B. `"{GAME_PORT}-{GAME_PORT+1}/udp"`. Mit `port_vars: {GAME_PORT: 2}` sucht `gs add-game` bei belegten Ports in diesen Schritten weiter.
  - `settings`: Felder für das Einstellungs-Formular. `type: choice` (Standard, mit `choices`, Werte nur `A-Z a-z 0-9 _ . : -`, optional als `{value, title}`), `type: bool` (Häkchen, `values: [an, aus]`, Standard `[true, false]`), `type: text` oder `type: secret` (mit `pattern` wie `[A-Za-z0-9_-]{8,32}`, Leerzeichen erlaubt). `description` erscheint als Hinweis neben dem Feld und darf Platzhalter wie `{SERVERFILES_DIR}` enthalten. `role: leitung` macht eine Einstellung nur für die Spielleitung sichtbar. `suggestions` (nur bei `text`) ist eine Liste zum Antippen, eigene Eingaben bleiben möglich. `version_of: minecraft` (nur bei `text`) ergänzt die Liste um die aktuellen Minecraft-Versionen und verhindert eine ältere Version als die der Welt. Nur mit `workshop: garrysmod`: `convar` (Konsolenvariable, die der Server beim Start setzt, nur bei `choice` und `bool`) und `gamemode` (gilt dann nur in diesem Spielmodus).
  - `info`: Zeilen für *Server-Infos*, entweder `key` (Wert aus der `.env`) oder `value` mit Platzhaltern wie `{HOST}:{QUERY_PORT}`. `role: leitung` erscheint nur unter *Admin-Infos*.
  - Optional: `map_key` (welche Variable als Map erscheint, Standard `MAP`, auch eine Liste: der erste gesetzte Wert zählt), `require` (Pflichtwerte vor dem Start, mit `key`, `title`, `hint`), `hint` (Hinweis nach `gs add-game`), `whitelist: minecraft`, `workshop: garrysmod` (Workshop-Sammlungen für Admins; die `docker-compose.yml` muss dann `./gs-files:/opt/custom:ro` einbinden und `${WORKSHOP_PARAMS:-}` in den Startparametern haben), `accept` (Zustimmung wie die Minecraft-EULA, mit `key`, `title`, `url`), `managed_params` (für `gs template-update`).

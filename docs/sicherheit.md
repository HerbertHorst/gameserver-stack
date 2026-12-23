# Sicherheit

[← Zur Übersicht](../README.md)

## Sicherheit

- Zu Hause ist kein Port offen. Der Tunnel wird nur ausgehend aufgebaut.
- Die WireGuard-Schlüssel entstehen auf Unraid (X25519, wie `wg genkey`). Der Befehl für den VPS enthält dessen privaten Schlüssel. Er steht deshalb nur für Admins im Dashboard, beginnt mit einem Leerzeichen (bleibt so aus der Bash-Historie) und gehört nicht in Chats oder Tickets. Wer ihn verloren hat: *VPS verbinden* mit *Neue Schlüssel erzeugen*.
- Das Admin-Passwort aus der Unraid-Vorlage liest nur der Start des Containers, Dashboard und Watcher laufen ohne diese Variable. Unraid speichert Vorlagenwerte allerdings im Klartext (USB-Stick, `docker inspect`). Wer das nicht möchte, ändert das Passwort nach der ersten Anmeldung unter *Konto*. Der Wert in der Vorlage gilt dann nicht mehr, solange er dort unverändert bleibt.
- `AllowedIPs` auf Unraid-Seite enthält nur den VPS. Im Gateway sind nur die Ports der angelegten Spiele und Port 1337 vom VPS erlaubt, alles andere wird verworfen. Auf dem VPS lässt das Skript nur die Port-Bereiche aus `gateway.public_ports` in den Tunnel, das Dashboard erreicht nur Caddy auf dem VPS selbst.
- Die Dashboard-Knöpfe rufen feste Befehle ohne Shell auf. Eingaben werden doppelt geprüft (OliveTin und `gs.py` gegen `games.yml`), über das Dashboard lassen sich nur die freigegebenen Einstellungen ändern. Ports, Pfade, `MEM_LIMIT`, `EULA`, `WHITELIST` und `OPS` sind als Einstellung gesperrt. Die RAM-Grenze ändern nur Admins über einen eigenen Knopf.
- Rechte pro Spiel gelten auch für direkte API-Aufrufe: OliveTin lehnt fremde Aktionen ab, bevor sie laufen.
- Der Steuer-Container hat Zugriff auf den Docker-Socket. Wer das Dashboard als Admin bedienen kann, kann Spiele, Benutzer und das Gateway verwalten, aber keine eigenen Befehle ausführen.
- **HTTPS endet auf dem VPS.** Zwischen VPS und Unraid läuft das Dashboard unverschlüsselt durch den WireGuard-Tunnel. Wer den VPS übernimmt, kann Dashboard-Passwörter mitlesen. Deshalb für das Dashboard keine Passwörter verwenden, die woanders auch gelten, und den VPS aktuell halten.
- **Anmeldungen aus dem Internet:** Caddy auf dem VPS markiert jeden Anmeldeversuch, fail2ban sperrt eine IP nach 10 Versuchen in 10 Minuten für eine Stunde (nur Port 80 und 443, Spiele bleiben erreichbar). Das mitgelieferte sshd-Jail von Ubuntu sperrt auf dieselbe Weise SSH-Passwortversuche. Caddy lässt nur Anfragen bis 64 KB durch und sperrt den Endpunkt `PasswordHash` in allen Schreibweisen. Prüfen auf dem VPS: `fail2ban-client status gameserver-stack`, entsperren: `fail2ban-client set gameserver-stack unbanip <IP>`.
- Für das Admin-Konto ein langes, eigenes Passwort verwenden, am besten nur im Heimnetz (`http://<unraid>:1337`) anmelden und unterwegs ein Spieler-Konto nutzen. SSH auf dem VPS besser nur mit Schlüssel.
- **Spielserver sind vom Heimnetz getrennt** (Unraid-Vorlage: *Spielserver vom Heimnetz trennen* = 1). Bei jedem Start setzt der Steuer-Container über einen kurzen Hilfscontainer Firewall-Regeln auf Unraid (Ketten `GS-ISOLATE` in `DOCKER-USER` und `GS-ISOLATE-IN` in `INPUT`): Spiele erreichen das Internet und DNS, aber keine privaten Adressen (Heimnetz, Router, andere Docker-Netze), nicht Unraid selbst und nicht das Dashboard. Antworten auf Verbindungen von außen und vom Gateway gehen weiter durch. Prüfen im Unraid-Terminal: `iptables -S GS-ISOLATE`. Mit 0 werden die Regeln beim nächsten Start entfernt.
- Anmeldungen am Dashboard gelten 30 Tage. OliveTin stellt sie für ein Jahr aus und liest sie nur beim Start, deshalb startet das Dashboard nachts um 4 Uhr für ein paar Sekunden neu, wenn es neue Anmeldungen gab, und kürzt sie dabei.
- Die WireGuard-Schlüssel in `wireguard/` gehören root (das Gateway läuft dafür mit `PUID=0`). Der Befehl für den VPS steht nur in der Karte *VPS-Verbindung*, solange der Tunnel nicht steht. Danach zeigt ihn der Knopf *Befehl für den VPS anzeigen* (nur Admins).
- Wer einen Benutzer löscht, entfernt auch dessen Spielleitungen und Sperren aus `games.yml`. Ein später neu angelegter Benutzer mit demselben Namen erbt nichts.
- Der Steuer-Container ist auf 2 GB Arbeitsspeicher und 512 Prozesse begrenzt (`--memory=2g --pids-limit=512` in den Extra Parameters der Unraid-Vorlage).
- Spiel-Container laufen mit `no-new-privileges` und ohne `NET_RAW`.

# Konsole und Betrieb

[← Zur Übersicht](../README.md)

## Bedienung in der Konsole

Für alles, was nicht im Dashboard geht. Alle Befehle laufen im Steuer-Container, entweder per `docker exec -it gameserver-stack gs …` oder in der Container-Konsole aus dem Docker-Reiter.

| Befehl | Wirkung |
| --- | --- |
| `gs status` | Zustand von Gateway und Spielen |
| `gs start ark` / `gs stop ark` | wie die Dashboard-Knöpfe |
| `gs whitelist <spiel> add\|remove\|list [name]` | Minecraft-Spieler freischalten oder entfernen |
| `gs workshop <spiel> list\|add\|on\|off\|remove [link\|id]` | Workshop-Sammlungen von Garry's Mod; ein laufender Server startet neu |
| `gs add-game <name> <vorlage> [--ram <GB>] [--adopt]` | neues Spiel mit freien Ports und RAM-Grenze (Standard 16), danach `.env` prüfen und `gs apply`. Liegen im Datenordner schon Dateien, nur mit `--adopt` (im Dashboard: *Vorhandene Spieldaten übernehmen*) |
| `gs ram <spiel> <GB>` | RAM-Grenze ändern, 0 = keine Grenze; ein laufender Server startet neu |
| `gs template-update <spiel>` | Spiel auf den Stand seiner Vorlage bringen (neue Einstellungen), Werte bleiben |
| `gs info <spiel>` | Adresse, Passwörter und Einstellungen |
| `gs access` / `gs access <spiel> <benutzer> spieler\|leitung\|aus` | Zugriffe anzeigen bzw. festlegen |
| `gs remove-game <name>` | Spiel entfernen; Stack-Dateien wandern nach `stacks/.entfernt/`, Spieldaten bleiben |
| `gs templates` | verfügbare Vorlagen |
| `gs user add <name> [players\|admins]` | Benutzer anlegen oder Passwort setzen, sofort aktiv |
| `gs user del <name>` / `gs users` | Benutzer löschen bzw. auflisten |
| `gs apply` | Änderungen an `games.yml` oder `.env` aktivieren |
| `gs vps-command` | Befehl, der den VPS einrichtet (wie in der Karte *VPS-Verbindung*), `--script` zeigt das Skript selbst |
| `gs vps-check` | Tunnel, Domain und HTTPS prüfen |
| `gs vps-rules` | nur das Weiterleitungs-Skript für einen von Hand eingerichteten VPS |
| `gs logs` / `gs logs gateway` | Logs |

Benutzernamen dürfen Groß- und Kleinbuchstaben, Ziffern, Punkt, `-` und `_` enthalten. Beim Anmelden zählt die Schreibweise. Passwörter brauchen mindestens 10 Zeichen. Wer sein Passwort ändert oder vom Admin ein neues bekommt, wird auf allen Geräten abgemeldet.

### Arbeitsspeicher begrenzen

Jeder Server hat eine Obergrenze für den Arbeitsspeicher, Standard 16 GB. Admins wählen sie in *Neuen Server anlegen* (*RAM-Grenze (GB)*, 0 = keine Grenze) und ändern sie später unter *Verwaltung*, *RAM-Grenze ändern*. Ein laufender Server startet dafür neu, ein gestoppter übernimmt sie beim nächsten Start. In der Konsole: `gs ram <spiel> <GB>` oder `gs add-game … --ram <GB>`. Gespeichert wird sie als `MEM_LIMIT` in `stacks/<name>/.env`. Erreicht ein Server die Grenze, beendet Docker nur diesen Container. Unraid und andere Container bleiben verschont, im Spiel geht der Fortschritt seit dem letzten Speichern verloren. Die Karte des Spiels zeigt die aktuelle RAM-Auslastung und warnt ab 85 %. Dann im Spiel speichern und den Server neu starten oder die RAM-Grenze erhöhen. Automatisch gespeichert wird nicht. Hat Unraid Swap (z.B. über das Plugin Swap Manager), wird ein voller Server langsamer, statt sofort beendet zu werden, bis auch der Swap voll ist. Die Karte warnt dann, sobald der Server mehr als 256 MB Swap benutzt. Wurde ein Server wegen der Grenze beendet, steht das ebenfalls auf der Karte. Grobe Werte: ARK SE 8 bis 16 GB, ARK SA 16 bis 24 GB, Garry's Mod 2 bis 4 GB, The Forest 4 bis 8 GB, Minecraft etwa 2 GB mehr als `MEMORY`.

### Spiel-Updates und Versionen

Das Docker-Image eines Spiels ist nur die Hülle (Startskripte, SteamCMD, Java). Das Spiel selbst lädt es bei jedem Start:

- **Steam-Spiele** (ARK, Garry's Mod, The Forest): SteamCMD prüft bei jedem Start auf Updates. Kommt ein Spiel-Update und Freunde können deshalb nicht mehr beitreten, reicht *Neustart und Update* (Spielleitung). Server, die der Watcher bei Leerlauf stoppt, sind beim nächsten *Start* ohnehin aktuell.
- **Minecraft:** Die Version wählt die Spielleitung unter *Alle Einstellungen*, siehe [Minecraft](spiele.md#minecraft).
- ***Neustart und Update*** holt zusätzlich das neueste Image des Spiels. Ohne Internet bleibt es beim bisherigen. Ein normaler *Start* lädt kein Image, damit er schnell bleibt.

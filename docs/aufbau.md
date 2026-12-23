# Aufbau, Dateien und Releases

[← Zur Übersicht](../README.md)

## Bestandteile

| Container | Aufgabe | Wer verwaltet ihn |
| --- | --- | --- |
| `gameserver-stack` | Dashboard, Watcher, Verwaltungsbefehl `gs` | Unraid-Template, Updates per Klick |
| `gs-gateway` | WireGuard-Client und Port-Weiterleitung | wird vom Steuer-Container gestartet und aktualisiert |
| ein Container pro Spiel | der eigentliche Gameserver | Compose-Stack unter `stacks/<name>/` |

Im Projektordner (Standard `/mnt/user/appdata/gameserver-stack`) liegen nur deine Daten:

| Pfad | Inhalt |
| --- | --- |
| `games.yml` | Spieleliste, Ports, Einstellungen fürs Dashboard, Netz und Tunnel-IPs |
| `users.yml` | Dashboard-Benutzer mit Argon2-Hashes |
| `wireguard/wg0.conf` | WireGuard-Konfiguration des Gateways mit privatem Schlüssel |
| `wireguard/vps.key` | privater Schlüssel des VPS, steckt im Befehl für den VPS |
| `stacks/<spiel>/` | Compose-Datei und `.env` pro Spiel |
| `custom-templates/` | optional eigene Spiel-Vorlagen |
| `generated/` | wird bei jedem Start erzeugt, darunter auch die Dashboard-Konfiguration |

## Releases

Releases entstehen automatisch. Jeder Push auf `main`, der etwas am Image ändert (`app/`, `bin/`, `core/`, `templates/`, `Dockerfile`, `requirements.txt`, `games.example.yml`, `VERSION`), durchläuft die Tests und den Smoke-Test, veröffentlicht das Image `ghcr.io/herberthorst/gameserver-stack` mit `latest` und der Versionsnummer und legt danach das GitHub-Release mit Tag an. Unraid zeigt es als Update an. Schlägt ein Test fehl, gibt es weder Image noch Release.

- **Versionsnummer:** `VERSION` enthält Haupt- und Nebenversion, z.B. `1.1`. Die dritte Stelle zählt der Build selbst hoch (`v1.1.0`, `v1.1.1`, …). Für einen größeren Sprung `VERSION` ändern, z.B. auf `1.2`.
- **Kein Release:** bei reinen Doku-Änderungen (`README.md`, `docs/`, `unraid/`, `install.sh`, Tests) und bei Commits mit `[skip release]` in der ersten Zeile der Nachricht. Diese Pushes aktualisieren nur den Tag `edge` zum Testen.
- **Von Hand** geht weiterhin: Ein auf GitHub angelegtes Release baut das Image mit seiner Versionsnummer. Vorabversionen bekommen kein `latest`.
- Die Release-Notizen sind die Betreffzeilen der Commits seit dem letzten Release.

Basis-Image, WireGuard-Image, Python-Pakete und GitHub Actions sind auf feste Versionen und Prüfsummen gepinnt. Dependabot schlägt Aktualisierungen als Pull Request vor. Erst wenn du einen davon übernimmst, entsteht daraus ein Release.

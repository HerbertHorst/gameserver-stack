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

Jedes GitHub-Release baut über GitHub Actions das Image `ghcr.io/herberthorst/gameserver-stack` mit den Tags `latest` und der Versionsnummer, getestet und genau so veröffentlicht. Vorabversionen bekommen kein `latest`. Unraid zeigt neue Releases als Update an. Pushes auf `main` erzeugen den Tag `edge` zum Testen.

Basis-Image, WireGuard-Image, Python-Pakete und GitHub Actions sind auf feste Versionen und Prüfsummen gepinnt. Dependabot schlägt Aktualisierungen vor, sie kommen also nur mit einem neuen Release auf dein System.

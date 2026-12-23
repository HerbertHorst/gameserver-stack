# gameserver-stack

**Gameserver für den Freundeskreis auf dem eigenen Unraid, ohne offene Ports zu Hause.**
Deine Freunde starten, stoppen und konfigurieren die Server selbst in einem Web-Dashboard. Ins Internet kommen die Server über einen kleinen VPS mit öffentlicher IPv4 und einen WireGuard-Tunnel. Das funktioniert auch an Anschlüssen ohne eigene IPv4 (DS-Lite, CGNAT).

[![Build](https://github.com/HerbertHorst/gameserver-stack/actions/workflows/build.yml/badge.svg)](https://github.com/HerbertHorst/gameserver-stack/actions/workflows/build.yml)
[![Release](https://img.shields.io/github/v/release/HerbertHorst/gameserver-stack)](https://github.com/HerbertHorst/gameserver-stack/releases)
[![Lizenz: MIT](https://img.shields.io/badge/Lizenz-MIT-blue.svg)](LICENSE)

![Das Dashboard aus Sicht einer Mitspielerin: eine Zeile pro Spiel mit Status, Start, Stop, Server-Infos und Einstellungen](docs/img/dashboard-spiele.png)

**Inhalt:** [Wofür?](#wofür-ist-das) · [So funktioniert es](#so-funktioniert-es) · [Spiele](#unterstützte-spiele) · [Einrichtung](#einrichtung-in-vier-schritten) · [Screenshots](#screenshots) · [Dokumentation](#dokumentation) · [Sicherheit](#sicherheit-in-kürze)

## Wofür ist das?

Einen Gameserver in Docker zu starten ist einfach. Mühsam wird alles drumherum, sobald Freunde von außen mitspielen sollen:

| Das Problem | Was gameserver-stack daraus macht |
| --- | --- |
| **Keine öffentliche IPv4.** An vielen Glasfaser- und Kabelanschlüssen (DS-Lite, CGNAT) funktioniert eine Portfreigabe im Router gar nicht. | Ein VPS nimmt die Verbindungen der Mitspieler an und reicht sie durch einen WireGuard-Tunnel nach Hause. Den Tunnel baut Unraid von innen auf. |
| **Offene Ports im Heimnetz** will man eigentlich nicht. | Zu Hause ist kein Port offen. Die Spielserver sind zusätzlich vom Heimnetz getrennt: Sie erreichen das Internet, aber weder Router noch NAS noch andere Geräte. |
| **„Kannst du mal den Server starten?“** Nur du kommst an Unraid heran. | Jeder Freund bekommt ein Login. Im Dashboard starten und stoppen sie ihre Spiele selbst, wechseln die Map oder schalten Minecraft-Spieler frei, auch vom Handy. Jeder sieht nur die Spiele, die er sehen darf. |
| **Server laufen durch.** Sie belegen RAM, brauchen Strom, und die Spielwelt läuft ohne Spieler weiter. | Ist niemand mehr online, stoppt der Server nach 10 bis 15 Minuten von allein. Steam-Spiele holen sich beim nächsten Start das neueste Update. |
| **Den VPS einrichten** heißt WireGuard, Firewall-Regeln, Reverse-Proxy und Zertifikat von Hand. | Das Dashboard erzeugt einen einzigen Befehl. Auf dem VPS eingefügt, richtet er WireGuard, die Port-Weiterleitung, HTTPS fürs Dashboard und eine Login-Sperre ein. |
| **Jedes weitere Spiel** heißt wieder Ports aussuchen, Compose-Datei schreiben, Firewall anpassen. | *Neuen Server anlegen*, Spiel auswählen, Namen vergeben. Freie Ports kommen aus Bereichen, die schon freigegeben sind. Am VPS ist nichts mehr zu tun. |

**Wann du es nicht brauchst:** Du hast eine öffentliche IPv4, Portfreigaben stören dich nicht und du startest die Server ohnehin selbst. Dann reicht ein einzelner Gameserver-Container.

## So funktioniert es

```mermaid
flowchart LR
    F["Freunde<br/>Spiel und Browser"] -->|"Spiel-Ports<br/>und HTTPS"| V["VPS<br/>öffentliche IPv4"]
    V <==>|"WireGuard-Tunnel,<br/>von zu Hause aufgebaut"| G["gs-gateway"]
    subgraph U["Unraid zu Hause · kein offener Port"]
        G --> S["Spielserver<br/>ARK, Minecraft, …"]
        G --> D["gameserver-stack<br/>Dashboard und Watcher"]
        D -.->|"starten, stoppen,<br/>einstellen"| S
    end
```

- **Der VPS** ist nur Durchreiche: feste Port-Bereiche für die Spiele und HTTPS fürs Dashboard (Caddy mit automatischem Zertifikat). Die kleinste Größe reicht, Spielstände und Rechenlast bleiben zu Hause.
- **`gs-gateway`** hält den Tunnel und verteilt die Ports an die Spiel-Container.
- **`gameserver-stack`** ist der Steuer-Container: das Dashboard (gebaut auf [OliveTin](https://github.com/OliveTin/OliveTin)), ein Watcher für Live-Status und Idle-Stopp und der Verwaltungsbefehl `gs`. Er kommt als normales Unraid-Template, Updates erscheinen im Docker-Reiter.
- **Jedes Spiel** ist ein eigener Container aus einer Vorlage, mit eigener RAM-Grenze.

## Unterstützte Spiele

| Spiel | Vorlage | Im Dashboard |
| --- | --- | --- |
| ARK: Survival Evolved | `arkse` | Map, Multiplikatoren, PvE, Passwörter |
| ARK: Survival Ascended | `asa` | wie ARK: Survival Evolved (kein Idle-Stopp, das Spiel beantwortet keine Abfragen) |
| Minecraft (Java Edition) | `minecraft` | Version, Welt, Schwierigkeit, Spieler freischalten (Whitelist) |
| Garry's Mod | `garrysmod` | Sandbox oder TTT, TTT-Regeln, Workshop-Sammlungen an- und abschalten |
| BeamNG.drive (BeamMP) | `beamng` | Karte, Fahrzeuge pro Spieler, Spielerzahl, Servername |
| The Forest | `theforest` | Schwierigkeit |

Die Steam-Spiele laufen mit den bewährten [ich777-SteamCMD-Images](https://github.com/ich777/docker-steamcmd-server), Minecraft mit [itzg/minecraft-server](https://github.com/itzg/docker-minecraft-server). Ein weiteres Spiel ist ein Ordner mit drei Dateien, siehe [Eigene Spiel-Vorlage](docs/vorlagen.md). Einzelheiten zu Minecraft, Garry's Mod und BeamNG stehen unter [Spiele](docs/spiele.md).

## Einrichtung in vier Schritten

**Du brauchst:** Unraid 7, einen VPS mit öffentlicher IPv4 und Ubuntu oder Debian (getestet mit Ubuntu 26.04) und dort SSH-Zugang als root. Eine Domain ist nicht nötig.

**1. Unraid.** Im Unraid-Terminal (oben rechts das Symbol `>_`):

```bash
curl -fsSL https://raw.githubusercontent.com/HerbertHorst/gameserver-stack/main/install.sh | bash
```

Das legt nur die Vorlage für den Docker-Reiter an. Danach *Docker*, ganz unten *Add Container*, bei *Template* `gameserver-stack` wählen, **Admin-Name** und **Admin-Passwort** eintragen und *Apply*. Das Dashboard läuft jetzt unter `http://<unraid-ip>:1337`.

**2. VPS verbinden.** Im Dashboard unter *Verwaltung* auf *VPS verbinden* klicken und die IP-Adresse des VPS eintragen. Die Karte *VPS-Verbindung* zeigt danach einen Befehl. Per SSH als root auf dem VPS einfügen, Enter, fertig. Das Dashboard ist danach auch von außen erreichbar, ohne eigene Domain unter `https://<ip-mit-bindestrichen>.sslip.io`.

**3. Firewall beim VPS-Anbieter.** Eingehend freigeben: TCP 22, den WireGuard-Port (UDP), TCP 80 und 443 und die [Port-Bereiche der Spiele](docs/ports.md). Die genaue Liste nennt das Dashboard. Die Karte zeigt dann „Tunnel: verbunden“, und *Verbindung prüfen* testet alles von außen.

**4. Freunde und Server.** Unter *Verwaltung* *Benutzer anlegen* und *Neuen Server anlegen*. Die Adresse zum Beitreten steht bei jedem Spiel unter *Server-Infos*.

Mehr dazu, auch zu eigener Domain, vergessenem Passwort und dem Umstieg von Version 1: [Einrichtung im Detail](docs/einrichtung.md).

## Screenshots

| Verwaltung (nur Admins) | Einstellungen eines Spiels |
| --- | --- |
| [![Reiter Verwaltung: Tunnel-Status, Server anlegen, Zugriffe, Benutzer](docs/img/dashboard-verwaltung.png)](docs/img/dashboard-verwaltung.png) | [![Formular mit allen Einstellungen eines Minecraft-Servers](docs/img/dashboard-einstellungen.png)](docs/img/dashboard-einstellungen.png) |
| Tunnel-Status, VPS verbinden, Server anlegen und entfernen, RAM-Grenzen, wer welches Spiel sieht oder leitet, Benutzer. | Ein Formular pro Spiel, vorbelegt mit dem aktuellen Stand. Was Mitspieler ändern dürfen und was nur die Spielleitung, legt die Vorlage fest. |

<img src="docs/img/dashboard-handy.png" alt="Das Dashboard auf dem Handy" width="300">

Auf dem Handy sieht es genauso aus, nur untereinander. Die Aufnahmen zeigen eine Testumgebung mit Beispieldaten.

## Dokumentation

| Thema | Inhalt |
| --- | --- |
| [Einrichtung im Detail](docs/einrichtung.md) | alle Schritte ausführlich, eigene Domain, Passwort vergessen, Umstieg von Version 1 |
| [Dashboard und Rollen](docs/dashboard.md) | die drei Reiter, Mitspieler, Spielleitung und Admin, Server anlegen, Einstellungen |
| [Spiele](docs/spiele.md) | Minecraft (Version, Whitelist), Garry's Mod (TTT, Workshop), BeamNG.drive |
| [Konsole und Betrieb](docs/konsole.md) | der Befehl `gs`, RAM-Grenzen, Spiel-Updates und Versionen |
| [Ports](docs/ports.md) | welche Bereiche der VPS weiterleitet und welche Vorlage welche Ports nutzt |
| [Eigene Spiel-Vorlage](docs/vorlagen.md) | ein weiteres Spiel mit drei Dateien einbinden |
| [Sicherheit](docs/sicherheit.md) | was geschützt ist, wo die Grenzen liegen |
| [Aufbau, Dateien und Releases](docs/aufbau.md) | Container, Projektordner, wie Updates entstehen |

## Sicherheit in Kürze

- Zu Hause ist kein Port offen, der Tunnel wird nur ausgehend aufgebaut.
- Spielserver erreichen weder das Heimnetz noch Unraid selbst noch das Dashboard.
- Das Dashboard läuft von außen nur über HTTPS. Nach 10 Anmeldeversuchen in 10 Minuten sperrt der VPS die Adresse für eine Stunde.
- Dashboard-Knöpfe rufen feste Befehle auf, Eingaben werden doppelt geprüft. Wer nur mitspielt, kann nichts am System ändern.
- Steuer-Container und Gateway sind auf feste Versionen und Prüfsummen gepinnt. Neues kommt nur mit einem Release.

Wo die Grenzen liegen, zum Beispiel dass HTTPS auf dem VPS endet, steht unter [Sicherheit](docs/sicherheit.md).

## Updates

Jede Änderung am Programm auf `main` wird getestet und automatisch als Release mit dem Image `ghcr.io/herberthorst/gameserver-stack` veröffentlicht. Unraid zeigt es im Docker-Reiter als Update an, Server, Benutzer und Einstellungen bleiben dabei erhalten. Was sich geändert hat, steht bei den [Releases](https://github.com/HerbertHorst/gameserver-stack/releases), wie die Nummern entstehen unter [Aufbau, Dateien und Releases](docs/aufbau.md#releases).

## Lizenz

[MIT](LICENSE)

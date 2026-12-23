# gameserver-stack

Gameserver auf Unraid für einen Freundeskreis. Deine Freunde melden sich in einem Web-Dashboard an und starten oder stoppen die Server selbst. Ist niemand online, stoppt ein Server nach einer einstellbaren Zeit von allein, damit die Welt nicht weiterläuft. Wer zu Hause keine öffentliche IPv4 hat, bringt die Server über einen WireGuard-Tunnel zu einem kleinen VPS ins Internet.

- **Dashboard** mit Login pro Person, Start, Stop, Einstellungen und Live-Status (Spieler, Map). Admins legen dort Server an, verwalten Benutzer und legen fest, wer welches Spiel sieht oder leitet. Gebaut auf [OliveTin](https://github.com/OliveTin/OliveTin).
- **Idle-Stopp:** Ein Watcher fragt die Server ab (Steam-Query, bei Minecraft die Statusabfrage, bei BeamMP die offenen Verbindungen) und stoppt sie ohne Spieler.
- **WireGuard-Gateway:** ein dauerhafter Tunnel zum VPS, der Spiel-Ports und das Dashboard weiterreicht. Zu Hause muss kein Port offen sein. Den VPS richtet ein einziger Befehl ein, den das Dashboard erzeugt.
- **Spiele als Docker-Compose-Stacks** mit den bewährten [ich777-SteamCMD-Images](https://github.com/ich777/docker-steamcmd-server). Vorlagen für ARK: Survival Evolved, ARK: Survival Ascended, Garry's Mod, The Forest, Minecraft (Java) und BeamNG.drive (BeamMP). Eigene Vorlagen sind ein Ordner mit drei Dateien.
- **Updates über die Unraid-Oberfläche:** Der Steuer-Container ist ein normales Unraid-Template. Neue Releases erscheinen im Docker-Reiter als Update.

```
Spieler ──> VPS (öffentliche IPv4, iptables) ══WireGuard══> gs-gateway ──> Spiel-Container
Freunde ──> https://spiele.example.org (Caddy auf dem VPS) ══WireGuard══> gs-gateway ──> gameserver-stack (Dashboard)
                                                                                          └─> docker compose start/stop
```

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

## Einrichtung

Du brauchst Unraid 7, einen VPS mit öffentlicher IPv4 und Ubuntu oder Debian (getestet mit Ubuntu 26.04) sowie SSH-Zugang als root. Eine Domain ist nicht nötig.

**1. Unraid.** Im Unraid-Terminal (oben rechts das Symbol `>_`):

```bash
curl -fsSL https://raw.githubusercontent.com/HerbertHorst/gameserver-stack/main/install.sh | bash
```

Das legt die Vorlage für den Docker-Reiter an. Mit Cache-Pool landen die Spieldaten unter `/mnt/cache/appdata`. Dann *Docker*, ganz unten *Add Container*, bei *Template* `gameserver-stack` wählen, **Admin-Name** und **Admin-Passwort** eintragen und *Apply*. Das Dashboard läuft danach unter `http://<unraid-ip>:1337`, Anmeldung mit diesem Admin.

**2. VPS verbinden.** Im Dashboard unter *Verwaltung*, *VPS verbinden*: IP-Adresse des VPS, WireGuard-Port (Standard 51820) und wie das Dashboard aus dem Internet erreichbar sein soll. Zur Wahl stehen automatisch unter `<ip-mit-bindestrichen>.sslip.io` (nichts einzurichten), eine eigene Domain oder nur im Heimnetz. Das Formular erzeugt die WireGuard-Schlüssel und startet das Gateway. Danach steht in der Karte *VPS-Verbindung* ein Befehl. Den kopierst du und fügst ihn per SSH als root auf dem VPS ein. Er installiert WireGuard, die Weiterleitungen und Caddy (HTTPS mit Let's-Encrypt-Zertifikat), richtet alles für Neustarts ein und wartet, bis sich Unraid meldet. Er darf beliebig oft laufen, zum Beispiel nach einer Neuinstallation des VPS.

**3. Firewall beim VPS-Anbieter.** Eingehend freigeben: TCP 22, UDP für den WireGuard-Port, TCP 80 und 443 fürs Dashboard sowie die Port-Bereiche aus [Ports](#ports). Die genaue Liste zeigen der Befehl am Ende, das Formular und *Verbindung prüfen*. Bei IONOS steht das unter *Netzwerk*, *Firewall-Richtlinien*.

Danach zeigt die Karte *VPS-Verbindung* „Tunnel: verbunden“. *Verbindung prüfen* testet Tunnel, Domain und HTTPS von außen.

**4. Freunde und Server.** Unter *Verwaltung* *Benutzer anlegen* und *Neuen Server anlegen*. Neue Server bekommen Ports aus den freigegebenen Bereichen, auf dem VPS ist dafür nichts zu tun.

**Passwort vergessen?** In der Vorlage (Docker-Reiter, *Edit*) ein neues Admin-Passwort eintragen und *Apply*. Beim Start setzt der Container es für diesen Admin. Solange die Vorlage gleich bleibt, gilt ein im Dashboard geändertes Passwort.

**Später:** Ändern sich IP, Port oder Domain des VPS, *VPS verbinden* erneut ausfüllen und den neuen Befehl auf dem VPS ausführen. Die Schlüssel bleiben dabei gleich, außer du setzt den Haken bei *Neue Schlüssel erzeugen*.

**Ohne Skript:** `unraid/gameserver-stack.xml` nach `/boot/config/plugins/dockerMan/templates-user/my-gameserver-stack.xml` kopieren. **Von Hand eingerichteter VPS:** `gs vps-rules` gibt nur das Weiterleitungs-Skript aus, eine eigene `wireguard/wg0.conf` braucht unter `[Interface]` die Zeilen `PostUp = sh /config/forward/forward.sh up` und `PostDown = sh /config/forward/forward.sh down`.

### Umstieg von Version 1 (Installation per Skript im Projektordner)

Am einfachsten frisch einrichten. Spielstände liegen nicht im Projektordner, sondern bei den Spieldaten, und bleiben erhalten.

1. Version 1 anhalten: `cd /mnt/user/appdata/gameserver-stack && ./gs stop ark && ./gs down`.
2. Projektordner beiseite legen: `mv /mnt/user/appdata/gameserver-stack /mnt/user/appdata/gameserver-stack-v1`.
3. Einrichten wie oben. Im Dashboard einen ARK-Server mit dem Namen `ark` anlegen. Er nutzt die vorhandenen Spieldaten unter `<Spieldaten>/ark` samt Spielstand. Servername, Map und Passwörter unter *Alle Einstellungen* wie früher setzen.
4. Der VPS bekommt neue Schlüssel: Den Befehl aus dem Dashboard auf dem VPS ausführen, er ersetzt die alte Konfiguration und sichert sie vorher.

Wer den Projektordner behält, bekommt `games.yml`, `users.yml` und `stacks/` übernommen. Die alte WireGuard-Konfiguration gilt dann als von Hand eingerichtet. *VPS verbinden* mit Haken bei *Neue Schlüssel erzeugen* ersetzt sie. Alte Spiele bringt `gs template-update <spiel>` auf den Stand der Vorlagen, `gs cleanup-v1` räumt die Dateien der Version 1 weg.

## Dashboard

Drei Reiter:

- **Spiele:** eine Karte pro Spiel mit Status, Start, Stop, *Server-Infos* (Adresse, Beitrittspasswort) und den Einstellungen. Jeder sieht nur die Spiele, die er sehen darf.
- **Verwaltung** (nur Admins): Zustand des Tunnels und Befehl für den VPS, *VPS verbinden*, *Verbindung prüfen*, Gateway neu starten. Server aus einer Vorlage anlegen (mit RAM-Grenze) oder entfernen, RAM-Grenze ändern, festlegen, wer welches Spiel sieht oder leitet, Benutzer anlegen und löschen.
- **Konto:** eigenes Passwort ändern.

Rollen pro Spiel, festgelegt unter *Verwaltung*, *Zugriff festlegen*:

| Rolle | sieht und darf |
| --- | --- |
| Spielt mit (Standard für alle) | Start, Stop, Server-Infos, *Einstellungen* mit den Werten für alle (z.B. Map bei ARK), bei Minecraft Spieler freischalten |
| Spielleitung | statt dessen *Alle Einstellungen*, dazu *Admin-Infos* (Admin-Passwort, alle Werte), Neustart und Update, bei Minecraft Spieler entfernen und die EULA |
| Admin | alles, dazu bei Garry's Mod die Workshop-Sammlungen |
| Sieht das Spiel nicht | die Karte fehlt komplett, auch direkte Aufrufe werden abgelehnt |

Admins sehen und leiten alle Spiele. Neue Benutzer spielen bei allen Spielen mit, bis du etwas anderes festlegst. Die Rollen stehen in `games.yml` als `leaders` und `hidden_for` beim jeweiligen Spiel.

**Server anlegen:** *Neuen Server anlegen*, Spiel auswählen, Namen vergeben, RAM-Grenze prüfen (Standard 16 GB). Freie Ports werden automatisch gewählt, bei einem zweiten Minecraft-Server zum Beispiel 25566. Das Dashboard lädt danach kurz neu. Zufällig erzeugte Passwörter stehen in der Ausgabe und später unter *Admin-Infos*.

**Einstellungen:** Ein Knopf pro Spiel öffnet ein Formular mit allen Werten: Auswahllisten, Textfelder, Häkchen und Passwortfelder, vorbelegt mit dem aktuellen Stand. Passwortfelder leer lassen heißt unverändert. Gespeichert wird nur, was sich geändert hat, und ein laufender Server startet dafür einmal neu. Bei ARK: Map (alle), Max. Spieler, Dino-Level, Erfahrung, Zähmen, Ernten, Tageslänge, nur PvE, Position auf der Karte, Fadenkreuz, Servername, Server- und Admin-Passwort (Spielleitung).

Ausgaben von Aktionen landen im Protokoll von OliveTin. Das sieht nur, wer die Aktion selbst ausführen darf. Eingaben vom Typ Passwort werden dort geschwärzt.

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

Jeder Server hat eine Obergrenze für den Arbeitsspeicher, Standard 16 GB. Admins wählen sie in *Neuen Server anlegen* (*RAM-Grenze (GB)*, 0 = keine Grenze) und ändern sie später unter *Verwaltung*, *RAM-Grenze ändern*. Ein laufender Server startet dafür neu, ein gestoppter übernimmt sie beim nächsten Start. In der Konsole: `gs ram <spiel> <GB>` oder `gs add-game … --ram <GB>`. Gespeichert wird sie als `MEM_LIMIT` in `stacks/<name>/.env`. Erreicht ein Server die Grenze, beendet Docker nur diesen Container. Unraid und andere Container bleiben verschont, im Spiel geht der Fortschritt seit dem letzten Speichern verloren. Grobe Werte: ARK SE 8 bis 16 GB, ARK SA 16 bis 24 GB, Garry's Mod 2 bis 4 GB, The Forest 4 bis 8 GB, Minecraft etwa 2 GB mehr als `MEMORY`.

### Spiel-Updates und Versionen

Das Docker-Image eines Spiels ist nur die Hülle (Startskripte, SteamCMD, Java). Das Spiel selbst lädt es bei jedem Start:

- **Steam-Spiele** (ARK, Garry's Mod, The Forest): SteamCMD prüft bei jedem Start auf Updates. Kommt ein Spiel-Update und Freunde können deshalb nicht mehr beitreten, reicht *Neustart und Update* (Spielleitung). Server, die der Watcher bei Leerlauf stoppt, sind beim nächsten *Start* ohnehin aktuell.
- **Minecraft:** Die Version wählt die Spielleitung unter *Alle Einstellungen*, siehe [Minecraft](#minecraft).
- ***Neustart und Update*** holt zusätzlich das neueste Image des Spiels. Ohne Internet bleibt es beim bisherigen. Ein normaler *Start* lädt kein Image, damit er schnell bleibt.

## Ports

Am VPS gibt es nur eine öffentliche IP, also braucht jedes Spiel eigene Ports. Der VPS leitet feste Bereiche in den Tunnel (`gateway.public_ports` in `games.yml`), das Gateway auf Unraid verteilt sie auf die Spiele und verwirft alles, was zu keinem Spiel gehört. So muss für ein neues Spiel auf dem VPS nichts geändert werden.

| Bereich | gedacht für |
| --- | --- |
| 7777-7799/udp | ARK |
| 8766-8775/udp | The Forest |
| 25565-25574/tcp | Minecraft |
| 27015-27050/udp | Steam-Abfragen, Garry's Mod, The Forest |
| 30814-30823/tcp und /udp | BeamNG.drive (BeamMP) |

Standard-Ports der Vorlagen. Ist ein Port belegt, nimmt `gs add-game` automatisch den nächsten freien:

| Vorlage | Ports | Query |
| --- | --- | --- |
| `arkse` | 7777-7778/udp, 27015/udp | 27015 |
| `asa` | 7787/udp | keine, daher kein Idle-Stopp |
| `garrysmod` | 27025/udp | 27025 |
| `theforest` | 8766/udp, 27035/udp, 27036/udp | 27036 |
| `minecraft` | 25565/tcp | Minecraft-Statusabfrage auf 25565 |
| `beamng` | 30814/tcp, 30814/udp | offene Verbindungen auf 30814 |

RCON-Ports werden absichtlich nicht weitergeleitet.

Der Spielserver meldet sich bei Steam mit der Heim-IP. Über die Serverliste im Spiel klappt der Beitritt deshalb oft nicht. Zuverlässig ist ein Steam-Favorit mit `<VPS-IP>:<Query-Port>`.

## Minecraft

Vorlage `minecraft`: Minecraft Java Edition mit dem Image [itzg/minecraft-server](https://github.com/itzg/docker-minecraft-server), standardmäßig Paper.

```bash
gs add-game mc minecraft
```

Oder im Dashboard unter *Neuen Server anlegen*. Vor dem ersten Start muss jemand mit Spielleitung *Minecraft-EULA akzeptieren* klicken (oder `EULA=TRUE` in `stacks/mc/.env`), sonst startet der Server nicht. Damit akzeptierst du die [Minecraft-EULA](https://aka.ms/MinecraftEULA).

- **Nur freigeschaltete Spieler.** Die Whitelist ist immer an. Freunde trägst du im Dashboard unter *Spieler freischalten* ein, mit ihrem Namen aus Minecraft Java Edition. Der Name wird bei Mojang geprüft. Läuft der Server, gilt die Freigabe sofort, sonst ab dem nächsten Start. Die Liste steht in `WHITELIST` in der `.env` und wird bei jedem Start übernommen.
- **Einstellungen im Dashboard (Spielleitung):** Version, Schwierigkeit, Spielmodus, Welt, Max. Spieler und Sichtweite. Ein neuer Weltname legt beim nächsten Start eine neue Welt an, die anderen bleiben im Datenordner erhalten.
- **Version:** `LATEST` nimmt bei jedem Start die neueste. Eine feste Nummer wie im Launcher (z.B. `1.21.4` oder `26.1`) hält Server und Mitspieler auf demselben Stand, bis ihr gemeinsam wechselt. Die Liste zum Antippen kommt einmal am Tag von Mojang, eigene Eingaben gehen immer. Eine ältere Version als die, mit der die aktive Welt zuletzt gespielt wurde, lehnt das Dashboard ab, weil das die Welt beschädigen kann. Dafür eine neue Welt wählen. Paper braucht nach einem neuen Minecraft-Update manchmal ein paar Tage, bis dahin startet der Server mit der neuen Nummer nicht.
- **Ältere Minecraft-Server** (vor Version 1.1.0 angelegt): einmal `gs template-update <name>`, dann erscheint die Version im Formular.
- **Nur in der `.env`:** Server-Software (`TYPE`), Arbeitsspeicher für Java (`MEMORY`, etwa 2 GB unter der RAM-Grenze), Admins im Spiel (`OPS`), `MOTD`, `SEED`.
- **Beitreten:** Im Spiel unter Multiplayer *Server hinzufügen* mit der Adresse aus *Server-Infos*, z.B. `<VPS-IP>:25565`.
- **Zweiter Minecraft-Server:** bekommt automatisch Port 25566 usw.
- Bedrock Edition (Konsole, Handy) wird nicht unterstützt.

## Garry's Mod (TTT und Workshop)

Vorlage `garrysmod` mit dem Image [ich777/steamcmd:garrysmod](https://github.com/ich777/docker-steamcmd-server).

- **Spielmodus (Spielleitung):** *Alle Einstellungen*, *Spielmodus*: `sandbox` oder `terrortown` (Trouble in Terrorist Town, kommt mit dem Spiel). Andere Spielmodi kommen über eine Workshop-Sammlung, eingetragen wird ihr Ordnername.
- **Map (alle):** Name der Map ohne `.bsp`. Die Liste zum Antippen enthält die Standard-Maps und die Maps der aktiven Workshop-Sammlungen, eigene Eingaben gehen auch.
- **TTT-Einstellungen (Spielleitung):** Anteil der Verräter, höchstens so viele Verräter, Detektiv ab wie vielen Spielern und ihr Anteil, Mindestspieler für den Rundenstart, Eilmodus und Rundenzeiten, Vorbereitungszeit, Mapwechsel nach Runden oder Zeit, Startguthaben im Shop, Karma, Kampf nach der Runde. Sie gelten nur im Spielmodus `terrortown`. Beispiel Verräter 25 % (Standard): 1 Verräter bis 7 Spieler, 2 ab 8, 3 ab 12.
- **Workshop-Sammlungen (nur Admins):** *Workshop-Sammlung hinzufügen* mit dem Link zu einer öffentlichen oder nicht gelisteten Sammlung (auch ein einzelnes Addon geht). Unter *Workshop-Sammlungen* hakst du an, welche aktiv sind, oder entfernst eine. Der Server lädt beim Start die Addons aller aktiven Sammlungen, verschachtelte Sammlungen eingeschlossen, und Spieler laden sie beim Beitreten. So kann z.B. eine TTT-Sammlung aus sein, während Sandbox läuft, und umgekehrt. Ein laufender Server startet nach einer Änderung neu.
- **Warum nur Admins:** Addons sind Lua-Code, der auf dem Server und bei allen Spielern läuft. Nimm Sammlungen, die du selbst angelegt hast oder denen du vertraust. Beim Start fragt der Server die Sammlungen neu bei Steam ab, Änderungen des Sammlungs-Besitzers kommen also mit.
- **Wie es technisch läuft:** Die Liste steht in `stacks/<name>/workshop.json`. Vor jedem Start schreibt gs nach `stacks/<name>/gs-files/` die Addon-Liste (`garrysmod/cfg/srcds_workshop_ids.txt`, braucht Garry's Mod ab Version 2026.09.22), eine Lua-Datei mit `resource.AddWorkshop` für die Spieler und eine mit den TTT-Werten. Das Image kopiert sie über `/opt/custom/user.sh` in den Spielordner. Eigene Addons, die nicht im Workshop sind, kommen weiter nach `<Spieldaten>/<name>/garrysmod/addons`.
- **Ältere Garry's-Mod-Server** (vor Version 1.1.0 angelegt): einmal `gs template-update <name>`, dann erscheinen Spielmodus, TTT-Einstellungen und Workshop im Dashboard. Die Werte bleiben erhalten.

## BeamNG.drive (BeamMP)

Vorlage `beamng`: Mehrspieler-Server für BeamNG.drive über [BeamMP](https://beammp.com) mit dem Image [ich777/beamng-mp-server](https://github.com/ich777/docker-steamcmd-server). Spieler brauchen BeamNG.drive und den kostenlosen BeamMP-Launcher.

- **Schlüssel:** Der Server startet erst mit einem kostenlosen AuthKey von [keymaster.beammp.com](https://keymaster.beammp.com) (Anmeldung mit Discord, *Keys*, grünes Plus). Eintragen unter *Alle Einstellungen*. Ein Schlüssel gilt für einen gleichzeitig laufenden Server.
- **Einstellungen im Dashboard:** Karte (alle, 15 mitgelieferte Karten), Mod-Karte, Fahrzeuge pro Spieler, Max. Spieler, privat, Servername, Beschreibung, Schlüssel (Spielleitung).
- **KI-Verkehr:** BeamMP hat keinen Verkehr vom Server. Jeder Spieler startet ihn im Spiel selbst, jedes KI-Auto zählt als eines seiner Fahrzeuge. *Fahrzeuge pro Spieler* ist deshalb die Obergrenze für eigenes Auto plus Verkehr. Der Verkehr kostet Leistung auf den PCs der Spieler, nicht auf Unraid.
- **Mods:** Fahrzeug- und Karten-Mods als `.zip` (nicht entpacken) nach `<Spieldaten>/<name>/Resources/Client`, die Spieler laden sie beim Beitreten automatisch. Für eine Karten-Mod zusätzlich unter *Mod-Karte* den Ordnernamen eintragen, der in der `.zip` unter `levels/` steht. Lua-Plugins für den Server kommen in eigene Unterordner von `Resources/Server`. Die genauen Pfade stehen unter *Admin-Infos*.
- **Beitreten:** im BeamMP-Launcher *Direct Connect* mit IP und Port aus *Server-Infos*.

## Eigene Spiel-Vorlage

Ordner `custom-templates/<vorlage>/` im Projektordner mit drei Dateien anlegen, am besten `templates/garrysmod` aus diesem Repository kopieren:

- `docker-compose.yml`: Dienst `game` mit `container_name: ${STACK_NAME}`, `restart: "no"`, Netz `gs_games` mit `ipv4_address: ${GAME_IP}` und Label `gs.game`.
- `.env`: Variablen des Images. Platzhalter `__NAME__`, `__IP__` und `__DATAROOT__` werden beim Anlegen ersetzt, jedes `__RANDOM__` durch ein zufälliges Passwort.
- `game.yml`:
  - `title`, `ports` und `query` (`type` `a2s` für Steam-Spiele, `minecraft`, `tcpconn` (zählt offene TCP-Verbindungen, für Spiele ohne Statusabfrage) oder `none`, dazu `port`).
  - Ports können Variablen aus der `.env` enthalten, z.B. `"{GAME_PORT}-{GAME_PORT+1}/udp"`. Mit `port_vars: {GAME_PORT: 2}` sucht `gs add-game` bei belegten Ports in diesen Schritten weiter.
  - `settings`: Felder für das Einstellungs-Formular. `type: choice` (Standard, mit `choices`, Werte nur `A-Z a-z 0-9 _ . : -`, optional als `{value, title}`), `type: bool` (Häkchen, `values: [an, aus]`, Standard `[true, false]`), `type: text` oder `type: secret` (mit `pattern` wie `[A-Za-z0-9_-]{8,32}`, Leerzeichen erlaubt). `description` erscheint als Hinweis neben dem Feld und darf Platzhalter wie `{SERVERFILES_DIR}` enthalten. `role: leitung` macht eine Einstellung nur für die Spielleitung sichtbar. `suggestions` (nur bei `text`) ist eine Liste zum Antippen, eigene Eingaben bleiben möglich. `version_of: minecraft` (nur bei `text`) ergänzt die Liste um die aktuellen Minecraft-Versionen und verhindert eine ältere Version als die der Welt. Nur mit `workshop: garrysmod`: `convar` (Konsolenvariable, die der Server beim Start setzt, nur bei `choice` und `bool`) und `gamemode` (gilt dann nur in diesem Spielmodus).
  - `info`: Zeilen für *Server-Infos*, entweder `key` (Wert aus der `.env`) oder `value` mit Platzhaltern wie `{HOST}:{QUERY_PORT}`. `role: leitung` erscheint nur unter *Admin-Infos*.
  - Optional: `map_key` (welche Variable als Map erscheint, Standard `MAP`, auch eine Liste: der erste gesetzte Wert zählt), `require` (Pflichtwerte vor dem Start, mit `key`, `title`, `hint`), `hint` (Hinweis nach `gs add-game`), `whitelist: minecraft`, `workshop: garrysmod` (Workshop-Sammlungen für Admins; die `docker-compose.yml` muss dann `./gs-files:/opt/custom:ro` einbinden), `accept` (Zustimmung wie die Minecraft-EULA, mit `key`, `title`, `url`), `managed_params` (für `gs template-update`).

## Releases

Jedes GitHub-Release baut über GitHub Actions das Image `ghcr.io/herberthorst/gameserver-stack` mit den Tags `latest` und der Versionsnummer, getestet und genau so veröffentlicht. Vorabversionen bekommen kein `latest`. Unraid zeigt neue Releases als Update an. Pushes auf `main` erzeugen den Tag `edge` zum Testen.

Basis-Image, WireGuard-Image, Python-Pakete und GitHub Actions sind auf feste Versionen und Prüfsummen gepinnt. Dependabot schlägt Aktualisierungen vor, sie kommen also nur mit einem neuen Release auf dein System.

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

## Lizenz

MIT

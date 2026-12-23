# Einrichtung

[← Zur Übersicht](../README.md)

## Schritt für Schritt

Du brauchst Unraid 7, einen VPS mit öffentlicher IPv4 und Ubuntu oder Debian (getestet mit Ubuntu 26.04) sowie SSH-Zugang als root. Eine Domain ist nicht nötig.

**1. Unraid.** Im Unraid-Terminal (oben rechts das Symbol `>_`):

```bash
curl -fsSL https://raw.githubusercontent.com/HerbertHorst/gameserver-stack/main/install.sh | bash
```

Das legt die Vorlage für den Docker-Reiter an. Mit Cache-Pool landen die Spieldaten unter `/mnt/cache/appdata`. Dann *Docker*, ganz unten *Add Container*, bei *Template* `gameserver-stack` wählen, **Admin-Name** und **Admin-Passwort** eintragen und *Apply*. Das Dashboard läuft danach unter `http://<unraid-ip>:1337`, Anmeldung mit diesem Admin.

**2. VPS verbinden.** Im Dashboard unter *Verwaltung*, *VPS verbinden*: IP-Adresse des VPS, WireGuard-Port (Standard 51820) und wie das Dashboard aus dem Internet erreichbar sein soll. Zur Wahl stehen automatisch unter `<ip-mit-bindestrichen>.sslip.io` (nichts einzurichten), eine eigene Domain oder nur im Heimnetz. Das Formular erzeugt die WireGuard-Schlüssel und startet das Gateway. Danach steht in der Karte *VPS-Verbindung* ein Befehl. Den kopierst du und fügst ihn per SSH als root auf dem VPS ein. Er installiert WireGuard, die Weiterleitungen und Caddy (HTTPS mit Let's-Encrypt-Zertifikat), richtet alles für Neustarts ein und wartet, bis sich Unraid meldet. Er darf beliebig oft laufen, zum Beispiel nach einer Neuinstallation des VPS.

**3. Firewall beim VPS-Anbieter.** Eingehend freigeben: TCP 22, UDP für den WireGuard-Port, TCP 80 und 443 fürs Dashboard sowie die Port-Bereiche aus [Ports](ports.md). Die genaue Liste zeigen der Befehl am Ende, das Formular und *Verbindung prüfen*. Bei IONOS steht das unter *Netzwerk*, *Firewall-Richtlinien*.

Danach zeigt die Karte *VPS-Verbindung* „Tunnel: verbunden“. *Verbindung prüfen* testet Tunnel, Domain und HTTPS von außen.

**4. Freunde und Server.** Unter *Verwaltung* *Benutzer anlegen* und *Neuen Server anlegen*. Neue Server bekommen Ports aus den freigegebenen Bereichen, auf dem VPS ist dafür nichts zu tun.

**Passwort vergessen?** In der Vorlage (Docker-Reiter, *Edit*) ein neues Admin-Passwort eintragen und *Apply*. Beim Start setzt der Container es für diesen Admin. Solange die Vorlage gleich bleibt, gilt ein im Dashboard geändertes Passwort.

**Später:** Ändern sich IP, Port oder Domain des VPS, *VPS verbinden* erneut ausfüllen und den neuen Befehl auf dem VPS ausführen. Die Schlüssel bleiben dabei gleich, außer du setzt den Haken bei *Neue Schlüssel erzeugen*.

**Ohne Skript:** `unraid/gameserver-stack.xml` nach `/boot/config/plugins/dockerMan/templates-user/my-gameserver-stack.xml` kopieren. **Von Hand eingerichteter VPS:** `gs vps-rules` gibt nur das Weiterleitungs-Skript aus, eine eigene `wireguard/wg0.conf` braucht unter `[Interface]` die Zeilen `PostUp = sh /config/forward/forward.sh up` und `PostDown = sh /config/forward/forward.sh down`.

### Umstieg von Version 1 (Installation per Skript im Projektordner)

Am einfachsten frisch einrichten. Spielstände liegen nicht im Projektordner, sondern bei den Spieldaten, und bleiben erhalten.

1. Version 1 anhalten: `cd /mnt/user/appdata/gameserver-stack && ./gs stop ark && ./gs down`.
2. Projektordner beiseite legen: `mv /mnt/user/appdata/gameserver-stack /mnt/user/appdata/gameserver-stack-v1`.
3. Einrichten wie oben. Im Dashboard einen ARK-Server mit dem Namen `ark` anlegen und dabei *Vorhandene Spieldaten übernehmen* ankreuzen. Er nutzt dann die vorhandenen Spieldaten unter `<Spieldaten>/ark` samt Spielstand. Servername, Map und Passwörter unter *Alle Einstellungen* wie früher setzen.
4. Der VPS bekommt neue Schlüssel: Den Befehl aus dem Dashboard auf dem VPS ausführen, er ersetzt die alte Konfiguration und sichert sie vorher.

Wer den Projektordner behält, bekommt `games.yml`, `users.yml` und `stacks/` übernommen. Die alte WireGuard-Konfiguration gilt dann als von Hand eingerichtet. *VPS verbinden* mit Haken bei *Neue Schlüssel erzeugen* ersetzt sie. Alte Spiele bringt `gs template-update <spiel>` auf den Stand der Vorlagen, `gs cleanup-v1` räumt die Dateien der Version 1 weg.

# Dashboard und Rollen

[← Zur Übersicht](../README.md)

![Reiter Verwaltung](img/dashboard-verwaltung.png)

## Dashboard

Drei Reiter:

- **Spiele:** eine Karte pro Spiel mit Status, Start, Stop, *Server-Infos* (Adresse, Beitrittspasswort) und den Einstellungen. Jeder sieht nur die Spiele, die er sehen darf.
- **Verwaltung** (nur Admins): Zustand des Tunnels und Befehl für den VPS, *VPS verbinden*, *Verbindung prüfen*, Gateway neu starten. Server aus einer Vorlage anlegen (mit RAM-Grenze) oder entfernen, nach einem Update auf den Stand der neuen Vorlage bringen, RAM-Grenze ändern, festlegen, wer welches Spiel sieht oder leitet, Benutzer anlegen und löschen.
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

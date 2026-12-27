# Spiele: Minecraft, Garry's Mod, BeamNG.drive

[← Zur Übersicht](../README.md)

Allgemeines zu Updates und Versionen steht unter [Konsole und Betrieb](konsole.md#spiel-updates-und-versionen).

## Minecraft

Vorlage `minecraft`: Minecraft Java Edition mit dem Image [itzg/minecraft-server](https://github.com/itzg/docker-minecraft-server), standardmäßig Paper.

```bash
gs add-game mc minecraft
```

Oder im Dashboard unter *Neuen Server anlegen*. Vor dem ersten Start muss jemand mit Spielleitung *Minecraft-EULA akzeptieren* klicken (oder `EULA=TRUE` in `stacks/mc/.env`), sonst startet der Server nicht. Damit akzeptierst du die [Minecraft-EULA](https://aka.ms/MinecraftEULA).

- **Nur freigeschaltete Spieler.** Die Whitelist ist immer an. Freunde trägst du im Dashboard unter *Spieler freischalten* ein, mit ihrem Namen aus Minecraft Java Edition. Der Name wird bei Mojang geprüft. Läuft der Server, gilt die Freigabe sofort, sonst ab dem nächsten Start. Die Liste steht in `WHITELIST` in der `.env` und wird bei jedem Start übernommen.
- **Einstellungen im Dashboard (Spielleitung):** Version, Schwierigkeit, Spielmodus, Welt, Max. Spieler und Sichtweite. Ein neuer Weltname legt beim nächsten Start eine neue Welt an, die anderen bleiben im Datenordner erhalten.
- **Version:** `LATEST` nimmt bei jedem Start die neueste. Eine feste Nummer wie im Launcher (z.B. `1.21.4` oder `26.1`) hält Server und Mitspieler auf demselben Stand, bis ihr gemeinsam wechselt. Die Liste zum Antippen kommt einmal am Tag von Mojang, eigene Eingaben gehen immer. Eine ältere Version als die, mit der die aktive Welt zuletzt gespielt wurde, lehnt das Dashboard ab, weil das die Welt beschädigen kann. Dafür eine neue Welt wählen. Paper braucht nach einem neuen Minecraft-Update manchmal ein paar Tage, bis dahin startet der Server mit der neuen Nummer nicht.
- **Ältere Minecraft-Server** (vor Version 1.1.0 angelegt): unter *Verwaltung* einmal *Server auf neue Vorlage bringen* (oder `gs template-update <name>`), dann erscheint die Version im Formular.
- **Nur in der `.env`:** Server-Software (`TYPE`), Arbeitsspeicher für Java (`MEMORY`, etwa 2 GB unter der RAM-Grenze), Admins im Spiel (`OPS`), `MOTD`, `SEED`.
- **Beitreten:** Im Spiel unter Multiplayer *Server hinzufügen* mit der Adresse aus *Server-Infos*, z.B. `<VPS-IP>:25565`.
- **Zweiter Minecraft-Server:** bekommt automatisch Port 25566 usw.
- Bedrock Edition (Konsole, Handy) wird nicht unterstützt.

## Garry's Mod (TTT und Workshop)

Vorlage `garrysmod` mit dem Image [ich777/steamcmd:garrysmod](https://github.com/ich777/docker-steamcmd-server).

- **Spielmodus (Spielleitung):** *Alle Einstellungen*, *Spielmodus*: `sandbox` oder `terrortown` (Trouble in Terrorist Town, kommt mit dem Spiel). Andere Spielmodi kommen über eine Workshop-Sammlung, eingetragen wird ihr Ordnername.
- **Map (alle):** Name der Map ohne `.bsp`. Vorgeschlagen werden nur Maps, die der Server wirklich hat. Er meldet sie bei jedem Start selbst: die beiden mitgelieferten (`gm_construct`, `gm_flatgrass`), eigene im Ordner `maps` und alle aus den geladenen Workshop-Addons. Unter dem Feld stehen sie nach Sammlung gruppiert zum Antippen. Maps aus ausgeschalteten Sammlungen stehen ausgegraut darunter und lassen sich erst wählen, wenn die Sammlung wieder aktiv ist. Eine neue Sammlung zeigt ihre Maps, nachdem der Server einmal mit ihr gestartet ist. Wer von Hand eine Map einträgt, die der Server nicht hat, bekommt beim Speichern einen Hinweis. Fehlt die Map beim Start, läuft der Server ohne Map weiter und niemand kann beitreten. Die Statuskarte zeigt dann „Läuft ohne Map“.
- **TTT-Einstellungen (Spielleitung):** Anteil der Verräter, höchstens so viele Verräter, Detektiv ab wie vielen Spielern und ihr Anteil, Mindestspieler für den Rundenstart, Eilmodus und Rundenzeiten, Vorbereitungszeit, Mapwechsel nach Runden oder Zeit, Startguthaben im Shop, Karma, Kampf nach der Runde. Sie gelten nur im Spielmodus `terrortown`. Beispiel Verräter 25 % (Standard): 1 Verräter bis 7 Spieler, 2 ab 8, 3 ab 12.
- **Workshop-Sammlungen (nur Admins):** *Workshop-Sammlung hinzufügen* mit dem Link zu einer öffentlichen oder nicht gelisteten Sammlung (auch ein einzelnes Addon geht). Unter *Workshop-Sammlungen* hakst du an, welche aktiv sind, oder entfernst eine. Neben jeder Sammlung führt *Im Steam Workshop ansehen* zu ihrer Seite, um vorher reinzusehen. Der Server lädt beim Start die Addons aller aktiven Sammlungen, verschachtelte Sammlungen eingeschlossen, und Spieler laden sie beim Beitreten. So kann z.B. eine TTT-Sammlung aus sein, während Sandbox läuft, und umgekehrt. Ein laufender Server startet nach einer Änderung neu.
- **Warum nur Admins:** Addons sind Lua-Code, der auf dem Server und bei allen Spielern läuft. Nimm Sammlungen, die du selbst angelegt hast oder denen du vertraust. Beim Start fragt der Server die Sammlungen neu bei Steam ab, Änderungen des Sammlungs-Besitzers kommen also mit.
- **Wie es technisch läuft:** Die Liste steht in `stacks/<name>/workshop.json`. Vor jedem Start trägt gs die größte aktive Sammlung als `WORKSHOP_PARAMS=+host_workshop_collection <ID>` in die `.env` ein, der Server lädt sie selbst. Garry's Mod nimmt dort nur eine Sammlung. Die Addons weiterer Sammlungen und einzelne Addons lädt deshalb `/opt/custom/user.sh` vor dem Start per SteamCMD und legt sie als `gameserver_stack_<ID>.gma` nach `garrysmod/addons`. Was dabei schiefgeht, steht im Log des Containers. Dazu kommen aus `stacks/<name>/gs-files/` eine Lua-Datei mit `resource.AddWorkshop` für die Spieler und eine mit den TTT-Werten. Wer `+host_workshop_collection` selbst in `EXTRA_PARAMS` eingetragen hat, sollte es dort entfernen, sonst lädt der Server immer diese Sammlung. Eigene Addons, die nicht im Workshop sind, kommen weiter nach `<Spieldaten>/<name>/garrysmod/addons`.
- **Ältere Garry's-Mod-Server** (vor Version 1.1.0 angelegt): unter *Verwaltung* einmal *Server auf neue Vorlage bringen* (oder `gs template-update <name>`), dann erscheinen Spielmodus, TTT-Einstellungen und Workshop im Dashboard. Die Werte bleiben erhalten.

## BeamNG.drive (BeamMP)

Vorlage `beamng`: Mehrspieler-Server für BeamNG.drive über [BeamMP](https://beammp.com) mit dem Image [ich777/beamng-mp-server](https://github.com/ich777/docker-steamcmd-server). Spieler brauchen BeamNG.drive und den kostenlosen BeamMP-Launcher.

- **Schlüssel:** Der Server startet erst mit einem kostenlosen AuthKey von [keymaster.beammp.com](https://keymaster.beammp.com) (Anmeldung mit Discord, *Keys*, grünes Plus). Eintragen unter *Alle Einstellungen*. Ein Schlüssel gilt für einen gleichzeitig laufenden Server.
- **Einstellungen im Dashboard:** Karte (alle, 15 mitgelieferte Karten), Mod-Karte, Fahrzeuge pro Spieler, Max. Spieler, privat, Servername, Beschreibung, Schlüssel (Spielleitung).
- **KI-Verkehr:** BeamMP hat keinen Verkehr vom Server. Jeder Spieler startet ihn im Spiel selbst, jedes KI-Auto zählt als eines seiner Fahrzeuge. *Fahrzeuge pro Spieler* ist deshalb die Obergrenze für eigenes Auto plus Verkehr. Der Verkehr kostet Leistung auf den PCs der Spieler, nicht auf Unraid.
- **Mods:** Fahrzeug- und Karten-Mods als `.zip` (nicht entpacken) nach `<Spieldaten>/<name>/Resources/Client`, die Spieler laden sie beim Beitreten automatisch. Für eine Karten-Mod zusätzlich unter *Mod-Karte* den Ordnernamen eintragen, der in der `.zip` unter `levels/` steht. Lua-Plugins für den Server kommen in eigene Unterordner von `Resources/Server`. Die genauen Pfade stehen unter *Admin-Infos*.
- **Beitreten:** im BeamMP-Launcher *Direct Connect* mit IP und Port aus *Server-Infos*.

# Ports

[← Zur Übersicht](../README.md)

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

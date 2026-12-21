# Probes: mehrere Messpunkte

Eine **Probe** ist ein zweiter, normal installierter netprobe, der für den **Master** mitmisst: dauerhaft (Dauerping,
WAN, VoIP, Traceroute, System Health, Speedtest, Retransmissions) und bei der [Fehlersuche](fehlersuche.md). Eingerichtet
und ausgewertet wird alles am Master.

## Einrichten

1. **Master** (beim Kunden): Seite *Probes › Probe hinzufügen*. Name und Standort eintragen, Lage wählen:
   - *Im gleichen Netz*: anderer Switch, andere Etage, anderes Gebäude
   - *An einem anderen Standort*: über VPN erreichbar
2. **Adresse des Masters** prüfen: Unter dieser Adresse muss die Probe ihn erreichen. Hinter einem VPN die
   interne Adresse angeben, sonst läuft die Messung am Tunnel vorbei.
3. Kopplungscode auf dem zweiten Gerät einlösen, entweder unter *Probes › Dieses Gerät* oder bei der Installation:

   ```bash
   sudo bash install.sh --probe='NP1-…'
   ```

4. Unter *Fehlersuche › Messung einrichten* erscheint die Probe mit Haken. Fertig.

Der Code gilt einmal und 48 Stunden. Nach einer Neuinstallation der Probe: *Neuer Code*.

| Verbindung | Wozu |
| --- | --- |
| Probe → Master, TCP 443 | Aufträge abholen, Ergebnisse abliefern (Pflicht) |
| Probe → Master, TCP 5201 | Durchsatzmessung (iperf3); ohne sie steht im Ergebnis ein Hinweis |
| Ping in beide Richtungen | Verlust und Latenz der Strecke |

`install.sh` öffnet bei aktiver UFW nur 80 und 443. Für den Durchsatz am Master: `sudo ufw allow 5201/tcp`.

## Ein Ziel, mehrere Geräte

Je Ziel wird am Master ausgewählt, welche Geräte es messen:

- **Beim Anlegen** eines Ziels (z. B. *WAN-Tests › Ziel hinzufügen*) unter *Messen auf*.
- **Nachträglich** unter *Probes › Was misst welches Gerät?*: eine Zeile je Ziel, eine Spalte je Gerät, Haken setzen.
  Dort stehen auch Speedtest und Retransmission-Monitoring.

Speedtests sind bei neuen Probes im gleichen Netz aus: Der Master misst den Anschluss schon, gleichzeitige Tests
verfälschen sich gegenseitig.

## Wo die Daten stehen

Am Master, an denselben Stellen wie die eigenen:

- auf der Seite des Tests, mit Gerätespalte und Auswahl *Alle Geräte / Dieses Gerät / Probe*
- im Dashboard und im Scheduler mit dem Zusatz „· Probenname“
- im Kundenbericht als eigene Quellen; Vergleichsdiagramme können Master und Probe übereinanderlegen

*Jetzt testen* misst sofort auf der Probe (Anmeldung und Mitschnitt samt Analyse beim VoIP-Test nur am Gerät selbst).

Die Probe liefert alle zehn Sekunden. Ist der Master nicht erreichbar, misst sie weiter und liefert danach nach, solange
ihre Rohdaten reichen (Dauerping 14 Tage).

| Aktion | Folge |
| --- | --- |
| Haken entfernen | Messung stoppt, bisherige Werte bleiben |
| Ziel am Master löschen | Ziel und Werte weg, auch auf der Probe |
| Probe am Master entfernen | ihre Ziele bleiben mit Verlauf abgeschaltet; ihre Speedtests und Retransmission-Tests werden gelöscht |
| *Verbindung trennen* auf der Probe | Ziele bleiben dort abgeschaltet als eigene |

Weiter nur auf dem jeweiligen Gerät: Packet Captures, iperf3, MTU-Test, Netzwerk-Diagnose, aktive Retransmission-Tests und
Traceroute ohne gespeichertes Ziel.

## Einstellungen kommen vom Master

Jede verbundene Probe übernimmt die Einstellungen beim nächsten Abruf, also nach wenigen Sekunden; war sie offline,
sobald sie wieder verbunden ist. *Probes › Einstellungen* zeigt den Stand je Probe (Einstellungen und Ziele).

| Verteilt | Bleibt je Gerät |
| --- | --- |
| Speedtest-Intervall und -Server, Retransmission-Intervall, Automatisierung an/aus | Interfaces, Pfade, Zeitzone, Aufbewahrungsfristen |
| Mitschnitt-Grenzen, Schwellwerte (`NETPROBE_REPORT_*`, `ANALYSIS_*`, `RETRANS_*`, Latenz) | Benutzer, Kennwörter, E-Mail-Versand, Wachtl-Clients, Briefkopf |
| Ziele, die der Probe zugeordnet sind | eigene Ziele, die direkt auf der Probe angelegt wurden |

- Auf der Probe sind *Einstellungen*, *Scheduler*-Schalter und die Ziele des Masters gesperrt. Nach *Verbindung trennen*
  gelten wieder ihre eigenen Einstellungen.
- Dafür brauchen Master und Probe Version 1.8.0. Ältere Probes messen bei der Fehlersuche weiter mit, zeigen aber *Update
  der Probe nötig*. Updates werden nicht verteilt.

## Was bei der Fehlersuche gemessen wird

Alle Geräte beginnen gleichzeitig (die Uhren müssen nicht übereinstimmen) und messen: eigenen Anschluss, eigenen
Router, Master, andere Probes, Internet-Referenzen, die eingetragenen Ziele, DNS, Broadcasts und Nachbar-Switch.
Danach folgt nacheinander je Probe der Durchsatz zum Master in beide Richtungen. Bei Probes an anderen Standorten
läuft dort zusätzlich ein Speedtest, damit der VPN-Durchsatz vergleichbar ist.

## Was daraus folgt

| Beobachtung | Verdacht |
| --- | --- |
| Master gestört, Probe am selben Router nicht | Anschluss des Masters – Router und Leitung sind entlastet |
| Nur eine Probe gestört | Switch, Uplink oder Kabel zu dieser Probe |
| Alle gestört, Strecke zwischen den Geräten sauber | Router bzw. Internetanschluss |
| Durchsatz rund 94 Mbit/s trotz Gigabit-Anschlüssen | Teilstrecke mit nur 100 Mbit/s |
| Gerät vom Master aus weg, von der Probe aus da | Strecke, nicht das Gerät |
| Verschiedene Router im selben Netz | zweiter DHCP-Server oder falsche Einstellung |
| VPN gestört, Internet an beiden Standorten gut | Tunnel |
| VPN gestört, Internet am anderen Standort schlecht | Anschluss dort |
| VPN-Durchsatz unter 40 % des langsameren Anschlusses | VPN-Gateway (CPU, Verschlüsselung) oder MTU/MSS |

## Grenzen

- Die Fehlersuche wertet den gemeinsamen Lauf aus und den Verlauf des Masters. Gespeicherte Werte der Probes fließen
  dort nicht ein, weil sie eine andere Strecke sehen.
- Die Uhren sollten stimmen (NTP): Gespeichert wird die Zeit der Probe.
- Schwache Hardware begrenzt den Durchsatz. Bei auffälligen Werten mit einem anderen Gerät gegenprüfen.
- Steht zwischen Master und Probe NAT, kann der Master die Probe nicht anpingen; dann zählt nur die Gegenrichtung.
- Höchstens 16 Probes.

## Sicherheit

- Die Probe verbindet sich nur per HTTPS und vergleicht den Schlüssel des Masters mit dem im Kopplungscode, bevor sie
  etwas sendet. Ein neuer TLS-Schlüssel am Master (`/etc/netprobe/tls/`) erfordert neue Codes.
- Der Master speichert nur Prüfsummen der Zugänge, die Probe ihren Zugang verschlüsselt.
- Eine Probe führt nur feste Auftragsarten aus (messen, Durchsatz zum eigenen Master, Speedtest, zugeordnetes Ziel sofort messen). SNMP-Zugänge
  werden nie an Probes gegeben.
- Verteilt werden nur die festen Felder aus `ManagedSettings`, geprüft auf Wertebereiche; Geheimnisse sind nie dabei. Auch
  Ziele und gelieferte Werte werden beim Empfang geprüft; eine Probe kann nur Werte zu ihren eigenen Zielen speichern.
- *Entfernen* am Master sperrt die Probe sofort.

## Technik

`probe_link.py` (Code, Auftrags-/Ergebnisformate, HTTPS mit Pin), `probe_hub.py` (Master: Anmeldung, Aufträge im
Speicher), `probe_agent.py` (Probe: fragt alle 3 s nach),
`runtime_settings.py` (geltende Werte: Master → eigene → Env; Abgleich über eine Prüfsumme im Abruf), `fault_probes.py` (Auswertung, rein). API:
`/api/remote-probes` (Verwaltung), `/api/remote/v1` (Probes, Bearer-Token). Tabelle `remote_probes`
(Migration `0020_remote_probes`), Ziele und Ergebnisse je
Gerät in `device_sync.py` (Migration `0021_device_targets`). CLI: `probe-join`.

# Probes: mehrere Messpunkte

Eine **Probe** ist ein zweiter, normal installierter netprobe, der auf Kommando des **Masters** mitmisst. Die
[Fehlersuche](fehlersuche.md) kann eine Störung dadurch nicht nur einem Abschnitt, sondern einer **Strecke** zuordnen.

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

## Was gemessen wird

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

- Ausgewertet wird der gemeinsame Lauf. Dauerpings und andere gespeicherte Tests, die **auf der Probe** laufen,
  fließen nicht ein; die Dauerüberwachung läuft auf dem Master, auch zu den Probes.
- Schwache Hardware begrenzt den Durchsatz. Bei auffälligen Werten mit einem anderen Gerät gegenprüfen.
- Steht zwischen Master und Probe NAT, kann der Master die Probe nicht anpingen; dann zählt nur die Gegenrichtung.
- Geplante Speedtests laufen auf jedem Gerät eigenständig weiter (Seite *Scheduler*). Auf Probes am besten abschalten.
- Höchstens 16 Probes.

## Sicherheit

- Die Probe verbindet sich nur per HTTPS und vergleicht den Schlüssel des Masters mit dem im Kopplungscode, bevor sie
  etwas sendet. Ein neuer TLS-Schlüssel am Master (`/etc/netprobe/tls/`) erfordert neue Codes.
- Der Master speichert nur Prüfsummen der Zugänge, die Probe ihren Zugang verschlüsselt.
- Eine Probe führt nur drei feste Auftragsarten aus (messen, Durchsatz zum eigenen Master, Speedtest). SNMP-Zugänge
  werden nie an Probes gegeben.
- *Entfernen* am Master sperrt die Probe sofort.

## Technik

`probe_link.py` (Code, Auftrags-/Ergebnisformate, HTTPS mit Pin), `probe_hub.py` (Master: Anmeldung, Aufträge im
Speicher), `probe_agent.py` (Probe: fragt alle 3 s nach), `fault_probes.py` (Auswertung, rein). API:
`/api/remote-probes` (Verwaltung), `/api/remote/v1` (Probes, Bearer-Token). Tabelle `remote_probes`
(Migration `0020_remote_probes`). CLI: `probe-join`.

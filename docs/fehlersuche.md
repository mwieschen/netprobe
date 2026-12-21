# Fehlersuche

Die Seite **Fehlersuche** beantwortet vor Ort die Frage: *Liegt der Fehler im lokalen Netz, an einem
Switch, am Router, am Provider, im VPN oder am Dienst?* Ein Lauf misst alle Abschnitte gleichzeitig,
bezieht die bereits gespeicherten Tests ein und nennt den wahrscheinlichsten Verdacht mit Messwerten.

## Ablauf beim Kunden

1. netprobe per Kabel an den Switch anschließen, an dem auch die betroffenen Geräte hängen.
2. **Fehlersuche › Messung einrichten**: Router, Provider, Internet und DNS werden automatisch erkannt.
   Eigene Ziele ergänzen:

   | Art | Wozu |
   | --- | --- |
   | Switch / Gerät im LAN | trennt „lokales Netz“ von „Router“. **Mindestens eines angeben.** |
   | Gerät im WLAN | trennt WLAN von Kabel |
   | Ziel hinter dem VPN | interne Adresse am anderen Standort |
   | VPN-Gegenstelle | öffentliche Adresse des anderen Standorts; trennt Tunnel von Gegenseite |
   | Dienst / Server | z. B. Telefonanlage, mit TCP-Port |

3. Vereinbarte Bandbreite eintragen und **Fehlersuche starten** (Standard: 1 Minute je Ziel, dazu Speedtest).
4. Ergebnis lesen, **Bericht erstellen**, Kunde/Standort/eigene Einschätzung ergänzen, übermitteln.

Tritt der Fehler nur sporadisch auf: **Dauerüberwachung starten** legt für die Ziele des Laufs Dauerpings an.
Später die Fehlersuche erneut starten – sie ordnet die gesammelten Ausfälle den Abschnitten zu.

## Was gemessen wird

- Ping zu allen Zielen **gleichzeitig** (alle 200 ms), TCP-Verbindungen bei Zielen mit Port
- eigener Anschluss: Geschwindigkeit, Duplex, Fehlerzähler
- Broadcast-Rate, Spanning-Tree-Änderungen, doppelte IP-Adressen, Nachbar-Switch (LLDP/CDP)
- DNS: Server des Kunden im Vergleich zu öffentlichen Servern
- Netzwerkpfad bis zum Provider, Pfad-MTU
- Speedtest mit gleichzeitigem Ping (Latenz unter Last)
- optional je Switch: Fehlerzähler aller Ports vor und nach der Messung (SNMPv2c)

Dazu kommen aus dem gewählten Zeitraum: Dauerping, WAN-Tests, Speedtest, VoIP, System Health, MTU,
Retransmissions, iperf3, Traceroute und Störungen der Wachtl-Clients.

## Wie der Verdacht entsteht

- Beschuldigt wird ein Abschnitt nur, wenn die Störung **auch dahinter** sichtbar ist. Ein Router, der Pings
  schlecht beantwortet, während das Internet dahinter sauber läuft, ist nicht die Ursache.
- Ist ein Abschnitt gestört, gelten Störungen dahinter als **Folge**.
- Mehrere Belege für dieselbe Ursache verstärken sich. Der Verlauf allein wiegt weniger als eine aktuelle
  Messung; was gerade gemessen wird, steht oben.
- Gleichzeitige Ausfälle mehrerer Ziele zählen als **eine** Störung mit gemeinsamem Ursprung.

Die Einstufung (*sehr wahrscheinlich, wahrscheinlich, möglich, schwacher Hinweis*) ist eine
Gewichtung der Belege, keine statistische Wahrscheinlichkeit. **Nicht geprüft** heißt nicht „in Ordnung“;
was gefehlt hat, steht unter „Hinweise und Grenzen der Messung“ – auch im Bericht.

## Grenzen

- Ohne [Probes](probes.md) wird von **einem** Punkt aus gemessen. Fehler zwischen anderen Switches sind dann nur
  über SNMP oder Wachtl-Clients sichtbar.
- Ohne LAN-Vergleichsgerät bleiben „lokales Netz“ und „Router“ beide im Verdacht.
- WLAN-Funkwerte (Signal, Kanal) werden nicht gemessen, nur die Erreichbarkeit von WLAN-Geräten.
- Der Speedtest belegt die Leitung etwa 30 Sekunden; während des Betriebs ggf. abschalten.

## Bericht

Nummer, Prüfsumme und **Kontrolle** wie beim [Kundenbericht](kundenbericht.md); der Bericht erscheint auf der Seite
*Berichte*. Der Briefkopf wird dort hinterlegt.

## Technik

`fault_service.py` misst und sammelt, `fault_analysis.py` bewertet (rein, ohne IO), `snmp_client.py` liest die
Switchports, `fault_report.py`/`fault_report_html.py` erzeugen den Bericht. API: `/api/faultfinder`,
Tabelle `fault_runs` (Migration `0019_fault_runs`). Es läuft immer nur eine Fehlersuche gleichzeitig.

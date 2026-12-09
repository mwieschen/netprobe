# Kundenbericht

Unter **Berichte** stellt der Administrator einen Prüfbericht für den Kunden zusammen – vom
Aufbau her wie der Verbindungsnachweis des Routing-Analyzers: Kopf mit Bericht-Nr., Ampel-Ergebnis,
Auftrag/Messumfang, Bewertung, Messverfahren, SHA-256-Prüfsumme und Unterschriftsfelder.

## Ablauf

1. **Neuer Bericht** – Titel, Kunde, Standort, Auftrag/Referenz, Prüfer und Berichtszeitraum
   (Schnellwahl 24 h, Gestern, 7 Tage, 30 Tage, dieser/letzter Monat).
2. **Tests und Daten** – je Testart die Messobjekte ankreuzen. Neben jedem Objekt steht, wie viele
   Messwerte im Zeitraum vorliegen.
3. **Inhalt je Test** – für jeden gewählten Test einzeln:
   * Kennzahlen (z. B. Verfügbarkeit, Paketverlust, Latenz ø/max/95 %-Perzentil, Ausfallzeit),
   * Diagramme je Messgröße,
   * Ausfallliste (Dauerping, WAN, VoIP, Dienst-Prüfung, Wachtl),
   * Messwert-Tabelle – bis 150 Messungen als Einzelwerte, darüber als Verlauf je Stunde/3 h/Tag/Woche,
   * ob der Test in die automatische Bewertung eingeht,
   * Speedtest: vereinbarte Download-/Upload-Rate (Bezugslinie im Diagramm, Erfüllungsgrad,
     Messungen unter 90 % werden markiert),
   * eine Anmerkung des Prüfers.
   Die Reihenfolge lässt sich mit ↑/↓ ändern.
4. **Vergleichsdiagramme** – mehrere Messreihen gleicher Einheit (z. B. Latenz mehrerer WAN-Ziele,
   des VoIP-Servers und eines Wachtl-Clients) in einem Diagramm, jede in eigener Farbe; darunter
   eine Tabelle (ø/min/max/95 %) und auf Wunsch jede Reihe noch einmal einzeln in derselben Farbe.
   Jede Quelle behält im ganzen Bericht ihre Farbe.
5. **Ergebnis und Empfehlung** (oben im Bericht), **Anmerkungen** (am Ende) und welche Standardteile
   erscheinen (Übersicht, Bewertung, Messverfahren, Unterschrift).
6. **Vorschau aktualisieren** zeigt den Bericht genau so, wie er gedruckt wird – mit Wasserzeichen
   „ENTWURF“. Erst **Bericht erstellen** vergibt die Nummer (`NP-2026-0001`) und speichert ihn.

Der **Briefkopf** (eigene Firma, Anschrift, Standard-Prüfer, Fußzeilen-Zusatz) wird einmal im Baukasten
hinterlegt und gilt für alle Berichte.

## Kontrolle

Beim Erstellen werden alle Werte des Berichts als Snapshot gespeichert; die SHA-256-Prüfsumme darüber
steht in der Fußzeile. **Kontrolle** in der Berichtsliste rechnet die Prüfsumme der Messdaten und der
HTML-Datei nach. Stimmt die Prüfsumme im vorgelegten Bericht mit der in netprobe überein, wurde der
Bericht nicht verändert. Der Bericht bleibt auch vollständig, wenn die Rohdaten später durch die
Retention gelöscht werden.

## Bewertungsprofile

Latenz, Jitter und Paketverlust von Dauerping, WAN-Tests, Wachtl-Messungen und VoIP werden je Test
nach einem **Bewertungsprofil** beurteilt (Auswahl im Baukasten unter „Inhalt je Test“). Standard ist
„Automatisch“: Ziele mit privater bzw. Link-local-Adresse (10/8, 172.16/12, 192.168/16, 169.254/16,
fc00::/7, fe80::/10) gelten als LAN, alles andere als Internet/WAN.

| Profil | Latenz ø auffällig / kritisch | Jitter ø auffällig | Verlust auffällig / kritisch |
|---|---|---|---|
| LAN (Kabel) | > 10 ms / > 30 ms | > 5 ms | > 0,1 % / ab 1 % |
| WLAN | > 30 ms / > 80 ms | > 15 ms | > 0,5 % / ab 2 % |
| Internet / WAN | zentrale Schwellen (s. u.) | zentral | zentral / ab 5 % bzw. 5 × Schwelle |
| Eigene Werte | frei; leere Felder = zentraler Wert | | |

Hintergrund: Für Sprache sind nach ITU-T G.114 bis 150 ms Laufzeit (eine Richtung) gut; davon
gehen Codec und Jitter-Puffer ab, der Rest gehört Internet und Anlage. Im LAN sollte die Laufzeit
daher praktisch null sein – die zentrale Schwelle (100 ms) ist dort ungeeignet.

ICMP-Werte zu Endgeräten (z. B. Telefonen) sind mit Vorsicht zu lesen: Geräte beantworten Pings
nachrangig und begrenzen sie teils, Sprache läuft dagegen meist priorisiert (DSCP EF). Aussagekräftig
sind Mittelwert, 95 %-Perzentil und Verlust sowie der **Vergleich gleicher Geräte** – nicht einzelne
Spitzen. Belastbaren Nachweis für Sprache liefert die Wachtl-Prüfart **rtp** (MOS, Jitter, Verlust).

Das gewählte Profil steht im Bericht unter jedem Test und unter „Messverfahren“.

## Sicherung

`scripts/backup.sh` sichert neben der Datenbank auch die Berichtsdateien
(`netprobe_<zeit>_reports.tar.gz`); `scripts/restore.sh` spielt sie mit der zugehörigen
Datenbank wieder ein. Ohne die Originaldatei meldet die Kontrolle „HTML-Datei fehlt“,
die Prüfsumme der Messdaten bleibt aber nachrechenbar.

## Bewertung

Die automatische Bewertung nutzt – soweit kein Bewertungsprofil greift – die vorhandenen Schwellwerte aus `/etc/netprobe/netprobe.env`
(`NETPROBE_REPORT_PING_LOSS_WARN_PCT`, `NETPROBE_REPORT_JITTER_WARN_MS`,
`NETPROBE_DIAGNOSTICS_PING_LATENCY_WARN_MS`, `NETPROBE_REPORT_UDP_LOSS_WARN_PCT`,
`NETPROBE_REPORT_TCP_RETRANSMIT_WARN`, `NETPROBE_REPORT_MTU_INFO_BELOW`,
`NETPROBE_RETRANS_WARN_THRESHOLD_PCT`, `NETPROBE_RETRANS_ALERT_THRESHOLD_PCT`):

| Befund | Auffällig | Kritisch |
|---|---|---|
| Paketverlust | über Schwelle | ab 5 % bzw. 5 × Schwelle |
| Verfügbarkeit (Messungen ok) | unter 100 % | unter 95 % |
| Ausfälle | ab 1 | zusammen ≥ 10 min |
| Latenz ø / Jitter ø | über Schwelle | – |
| Speedtest gegen vereinbarte Rate | ø unter 90 % | ø unter 50 % |
| TLS-Zertifikat (VoIP) | < 30 Tage gültig | < 7 Tage |
| Retransmission-Rate | ab Warnschwelle | ab Alarmschwelle |

## PDF

Mit installiertem WeasyPrint (macht `install.sh`) wird zusätzlich ein PDF mit Seitenzahlen erzeugt.
Ohne WeasyPrint: Bericht öffnen und im Browser **Drucken → Als PDF speichern** – das Layout ist
identisch, da die Diagramme als SVG eingebettet sind.

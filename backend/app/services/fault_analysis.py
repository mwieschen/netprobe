"""Fehlersuche: Eingrenzung der Störungsursache aus allen Messwerten (rein, ohne IO).

Der Weg vom Messgerät zum Ziel wird in **Abschnitte** zerlegt (:data:`SEGMENTS`). Alle
Abschnitte werden *gleichzeitig* gemessen; :func:`diagnose` vergleicht sie miteinander:

* Ein Abschnitt gilt nur dann als Ursache, wenn sich sein Problem auch **dahinter** zeigt
  oder dahinter nichts mehr antwortet. Verliert z. B. der Router Pings, das Internet
  dahinter aber nicht, beantwortet er Pings nur nachrangig – kein Fehler.
* Probleme hinter einem gestörten Abschnitt sind **Folgen**, kein eigener Verdacht.
* Jedes Indiz trägt eine Stärke (0–1) zu genau einer Ursache bei; mehrere Indizien
  derselben Ursache werden kumuliert (``1 − Π(1 − p)``). Die Einstufung ist regelbasiert
  und keine statistische Wahrscheinlichkeit – sie erscheint deshalb nur in Worten.

Datensammlung: ``fault_service.py``, Bericht: ``fault_report_html.py``.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from app.services.report_spec import PROFILES, fmt, fmt_duration

SEGMENTS: dict[str, str] = {
    "own": "Messanschluss",
    "lan": "Lokales Netz / Switche",
    "router": "Router / Firewall",
    "line": "Internetanschluss",
    "internet": "Internet",
    "dns": "Namensauflösung (DNS)",
    "vpn": "VPN / entfernte Netze",
    "service": "Dienste / Server",
}

ROLES: dict[str, str] = {
    "gateway": "Router",
    "provider": "Provider (erster Knoten)",
    "reference": "Internet-Referenz",
    "switch": "Switch",
    "lan": "Gerät im LAN",
    "wlan": "Gerät im WLAN",
    "vpn": "Ziel hinter dem VPN",
    "vpn_peer": "VPN-Gegenstelle (öffentliche Adresse)",
    "service": "Dienst / Server",
    # nur aus Sicht einer Probe
    "master": "Messgerät (Master)",
    "peer": "anderer Messpunkt",
}
USER_ROLES = ("switch", "lan", "wlan", "vpn", "vpn_peer", "service")

ROLE_SEGMENT = {
    "gateway": "router",
    "provider": "line",
    "reference": "internet",
    "switch": "lan",
    "lan": "lan",
    "wlan": "lan",
    "vpn": "vpn",
    "vpn_peer": "vpn",
    "service": "service",
}

# Ursache → (Abschnitt, Titel, empfohlene Schritte)
CAUSES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "own_link": (
        "own",
        "Anschluss des Messgeräts (Kabel, Dose oder Switchport)",
        (
            "Netzwerkkabel des Messgeräts tauschen und einen anderen Switchport verwenden, dann erneut messen.",
            "Portgeschwindigkeit und Duplex auf beiden Seiten auf „automatisch“ stellen.",
        ),
    ),
    "lan": (
        "lan",
        "Lokales Netz: gemeinsamer Switch oder Verkabelung",
        (
            "Verbindung zwischen Messgerät, Switch und Router prüfen (Uplink-Kabel, SFP, Portstatus).",
            "Messgerät direkt am Router anschließen und erneut messen – ist der Fehler weg, "
            "liegt er am Switch oder an der Strecke dazwischen.",
        ),
    ),
    "lan_loop": (
        "lan",
        "Broadcast-Sturm oder Netzwerkschleife im LAN",
        (
            "Nach doppelt gesteckten Kabeln und kleinen Tisch-Switches suchen; Uplinks nacheinander trennen.",
            "Spanning Tree bzw. Loop Protection und Storm Control auf den Switches aktivieren.",
        ),
    ),
    "lan_port": (
        "lan",
        "Fehlerhafter Switchport bzw. Kabel",
        (
            "Kabel und Patchung am genannten Port tauschen, Gegenstelle (Netzwerkkarte/SFP) prüfen.",
            "Speed/Duplex auf beiden Seiten vergleichen; danach die Fehlerzähler erneut beobachten.",
        ),
    ),
    "lan_ip": (
        "lan",
        "Doppelt vergebene IP-Adresse",
        (
            "Geräte mit den genannten MAC-Adressen suchen und einem davon eine andere Adresse geben.",
            "DHCP-Bereich und fest vergebene Adressen auf Überschneidung prüfen.",
        ),
    ),
    "lan_device": (
        "lan",
        "Einzelnes Gerät oder dessen Anschluss im LAN",
        (
            "Gerät einschalten bzw. prüfen, Netzwerkkabel und Switchport des Geräts tauschen.",
            "Prüfen, ob das Gerät Pings überhaupt beantwortet (Firewall).",
        ),
    ),
    "lan_branch": (
        "lan",
        "Strecke zu einem Messpunkt (Switch, Uplink oder Kabel)",
        (
            "Switch, an dem der genannte Messpunkt hängt, und dessen Uplink zum Hauptswitch prüfen.",
            "Probe direkt am Hauptswitch anschließen und erneut messen – ist der Fehler weg, liegt er an der "
            "Strecke dazwischen.",
        ),
    ),
    "lan_dhcp": (
        "lan",
        "Unterschiedliche Netzwerkeinstellungen (zweiter DHCP-Server oder Router)",
        (
            "Prüfen, ob ein zweiter Router oder DHCP-Server im Netz aktiv ist (z. B. mitgebrachter WLAN-Router).",
            "Gateway-Einträge der betroffenen Geräte vergleichen; fest eingetragene Werte korrigieren.",
        ),
    ),
    "wlan": (
        "lan",
        "WLAN-Verbindung",
        (
            "Signalstärke und Kanalbelegung am Gerät prüfen, Access Point und dessen Uplink kontrollieren.",
            "Gerät zum Vergleich per Kabel anschließen.",
        ),
    ),
    "router": (
        "router",
        "Router / Firewall am Standort",
        (
            "Auslastung (CPU, Sitzungen), Ereignisprotokoll und Firmwarestand des Routers prüfen.",
            "LAN-Port und Kabel zwischen Router und Switch tauschen.",
        ),
    ),
    "line": (
        "line",
        "Internetanschluss / Provider",
        (
            "Modem-/ONT-Status und Leitungswerte (Sync, Fehlerzähler) im Router ablesen.",
            "Störung beim Provider melden und diesen Bericht mitgeben.",
        ),
    ),
    "line_load": (
        "line",
        "Überlasteter Internetanschluss (hohe Latenz unter Last)",
        (
            "Verkehrspriorisierung (QoS/Smart Queue) im Router einrichten, Sprache/Video bevorzugen.",
            "Große Übertragungen (Backup, Cloud-Sync, Updates) begrenzen oder in die Nacht legen.",
        ),
    ),
    "line_speed": (
        "line",
        "Bandbreite deutlich unter dem Vertragswert",
        (
            "Messung ohne sonstige Nutzung wiederholen, auch direkt am Router bzw. Modem.",
            "Bleibt der Wert niedrig: beim Provider reklamieren und diesen Bericht mitgeben.",
        ),
    ),
    "internet": (
        "internet",
        "Störung im Internet hinter dem Anschluss",
        (
            "Netzwerkpfad im Bericht dem Provider melden (Routing/Peering); vor Ort ist nichts zu tun.",
            "Betroffene Ziele nach einigen Stunden erneut messen.",
        ),
    ),
    "dns": (
        "dns",
        "Namensauflösung (DNS-Server)",
        (
            "DNS-Server und dessen Weiterleitungen (Forwarder) prüfen, Dienst neu starten.",
            "Testweise einen anderen DNS-Server eintragen.",
        ),
    ),
    "vpn": (
        "vpn",
        "VPN-Tunnel",
        (
            "Tunnelstatus, Phase 1/2, Schlüsselwechsel (Rekey) und Ereignisprotokoll auf beiden Seiten prüfen.",
            "Routen und Firewallregeln für die betroffenen Netze kontrollieren.",
        ),
    ),
    "vpn_mtu": (
        "vpn",
        "Paketgröße im VPN (MTU/MSS)",
        (
            "MSS-Clamping am VPN-Gateway aktivieren bzw. die Tunnel-MTU verkleinern.",
            "ICMP „Fragmentation needed“ in der Firewall zulassen.",
        ),
    ),
    "vpn_slow": (
        "vpn",
        "VPN-Durchsatz deutlich unter den Internetanschlüssen",
        (
            "CPU-Last der VPN-Gateways während einer Übertragung prüfen; Verschlüsselung mit Hardware-Unterstützung "
            "(AES-GCM) oder ein anderes Protokoll verwenden.",
            "MTU/MSS des Tunnels und Bandbreitenbegrenzungen bzw. Priorisierung auf beiden Seiten kontrollieren.",
        ),
    ),
    "vpn_remote": (
        "vpn",
        "Gegenstelle des VPN (Internetanschluss oder Netz dort)",
        (
            "Internetanschluss und Router am entfernten Standort prüfen.",
            "Wenn möglich dort ebenfalls eine Messung ausführen.",
        ),
    ),
    "service": (
        "service",
        "Dienst oder Server selbst",
        (
            "Dienst und Auslastung auf dem Server prüfen; Firewallregel für den Port kontrollieren.",
            "Bei gehosteten Diensten den Betreiber informieren.",
        ),
    ),
}
_DEFAULT_CAUSE = {
    "own": "own_link",
    "lan": "lan",
    "router": "router",
    "line": "line",
    "internet": "internet",
    "dns": "dns",
    "vpn": "vpn",
    "service": "service",
}

_CONFIDENCE = (
    (0.85, "sehr wahrscheinlich"),
    (0.6, "wahrscheinlich"),
    (0.35, "möglich"),
    (0.0, "schwacher Hinweis"),
)
_FAIL_SCORE = 0.6
_WARN_SCORE = 0.2
_HISTORY_CAP = 0.8
_PATH_ORDER = {"own": 0, "lan": 1, "router": 2, "line": 3, "internet": 4, "dns": 5, "vpn": 5, "service": 5}


def confidence(score: float) -> str:
    return next(label for limit, label in _CONFIDENCE if score >= limit)


# --------------------------------------------------------------------------- #
# Einzelwerte
# --------------------------------------------------------------------------- #


def series_stats(series: list[float | None]) -> dict:
    """Kennzahlen einer Ping-Reihe; ``None`` = keine Antwort."""
    got = [x for x in series if x is not None]
    sent = len(series)
    out: dict = {
        "sent": sent,
        "recv": len(got),
        "lost": sent - len(got),
        "loss_pct": round((sent - len(got)) / sent * 100, 2) if sent else None,
        "avg": None,
        "min": None,
        "max": None,
        "p95": None,
        "jitter": None,
    }
    if got:
        srt = sorted(got)
        out.update(
            avg=round(sum(got) / len(got), 3),
            min=srt[0],
            max=srt[-1],
            p95=srt[min(len(srt) - 1, round((len(srt) - 1) * 0.95))],
        )
    if len(got) > 1:
        out["jitter"] = round(sum(abs(b - a) for a, b in zip(got, got[1:], strict=False)) / (len(got) - 1), 3)
    return out


def limits_for(role: str, th: dict) -> dict:
    """Schwellen je Rolle: LAN-/WLAN-Profil des Kundenberichts, sonst die zentralen WAN-Werte."""
    if role in ("gateway", "switch", "lan"):
        return PROFILES["lan"]
    if role == "wlan":
        return PROFILES["wlan"]
    return {
        "latency_warn_ms": th["latency_warn_ms"],
        "latency_crit_ms": th["latency_warn_ms"] * 2,
        "jitter_warn_ms": th["jitter_warn_ms"],
        "loss_warn_pct": th["loss_warn_pct"],
        "loss_crit_pct": max(5.0, th["loss_warn_pct"] * 5),
    }


def quality(ping: dict | None, lim: dict) -> dict:
    """``level`` 0 ok, 1 auffällig, 2 schlecht, 3 keine Antwort, ``None`` nicht gemessen.

    Verlust zählt erst ab zwei verlorenen Paketen: ein einzelnes ist bei kurzen Messungen Zufall.
    """
    if not ping or not ping.get("sent"):
        return {"level": None, "kinds": [], "text": "nicht gemessen"}
    if not ping["recv"]:
        return {"level": 3, "kinds": ["dead"], "text": "keine Antwort"}
    level, kinds, parts = 0, [], []
    loss, lost = ping["loss_pct"] or 0.0, ping["lost"]
    if lost >= 2 and loss > lim["loss_warn_pct"]:
        level = 2 if loss >= lim["loss_crit_pct"] and lost >= 3 else 1
        kinds.append("loss")
        parts.append(f"{fmt('pct', loss)} Paketverlust")
    avg = ping["avg"]
    if avg > lim["latency_warn_ms"]:
        level = max(level, 2 if avg > lim["latency_crit_ms"] else 1)
        kinds.append("latency")
        parts.append(f"Latenz ø {fmt('ms', avg)}")
    if (ping["jitter"] or 0) > lim["jitter_warn_ms"]:
        level = max(level, 1)
        kinds.append("jitter")
        parts.append(f"Jitter {fmt('ms', ping['jitter'])}")
    if not parts:
        parts.append(f"ø {fmt('ms', avg)}, {fmt('pct', loss)} Verlust")
    return {"level": level, "kinds": kinds, "text": ", ".join(parts)}


def seen_behind(up: dict, behind: list[dict]) -> bool:
    """Zeigt sich das Problem des Abschnitts ``up`` auch bei *allen* Zielen dahinter?

    Ein einziges besseres Ziel dahinter entlastet: dessen Pakete liefen über ``up``.
    """
    alive = [p for p in behind if p and p.get("recv")]
    if not alive:
        return True
    for kind in up["kinds"]:
        p = up["ping"]
        if kind == "loss" and min(a["loss_pct"] for a in alive) >= p["loss_pct"] * 0.5:
            return True
        if kind == "latency" and min(a["avg"] for a in alive) >= p["avg"] * 0.95:
            return True
        if kind == "jitter" and min(a["jitter"] or 0 for a in alive) >= p["jitter"] * 0.5:
            return True
        if kind == "dead":
            return False
    return False


# --------------------------------------------------------------------------- #
# Verlauf: Ausfälle dem Ursprung zuordnen
# --------------------------------------------------------------------------- #


def attribute_outages(sources: list[dict], tol_s: float = 90.0) -> list[dict]:
    """Ausfälle mehrerer Dauermessungen zeitlich abgleichen und dem Ursprung zuordnen.

    ``sources``: ``[{"name", "segment", "outages": [[von, bis], …], "always_down": bool}]``.
    Rückgabe je Störung: ``{"cause", "from", "until", "names": [...]}``, zeitlich sortiert.

    Ein LAN-Gerät allein (PC über Nacht aus) erklärt nie den Ausfall anderer Ziele; erst
    wenn gleichzeitig der Router fehlt, weist es auf das gemeinsame LAN.
    """
    usable = [s for s in sources if not s.get("always_down")]
    lan = [s for s in usable if s["segment"] in ("lan", "own")]
    path = [s for s in usable if s not in lan]
    n_inet = sum(1 for s in path if s["segment"] == "internet")

    def overlaps(a: tuple[float, float], b: tuple[float, float]) -> bool:
        return a[0] <= b[1] + tol_s and b[0] <= a[1] + tol_s

    items = sorted(((o[0], o[1], s) for s in path for o in s["outages"]), key=lambda x: x[0])
    groups: list[dict] = []
    for a, b, s in items:
        g = groups[-1] if groups else None
        if g and overlaps((g["from"], g["until"]), (a, b)):
            g["until"] = max(g["until"], b)
            if s not in g["src"]:
                g["src"].append(s)
        else:
            groups.append({"from": a, "until": b, "src": [s]})

    out: list[dict] = []
    for g in groups:
        segs = Counter(s["segment"] for s in g["src"])
        origin = min(segs, key=lambda k: _PATH_ORDER[k])
        cause = _DEFAULT_CAUSE[origin]
        if origin == "router":
            if n_inet and not segs["internet"]:
                continue  # Internet lief weiter: Router beantwortet nur Pings nicht
            span = (g["from"], g["until"])
            if any(overlaps(span, (o[0], o[1])) for s in lan for o in s["outages"]):
                cause = "lan"
        elif origin == "line" and n_inet and not segs["internet"]:
            continue  # gleiches gilt für den Provider-Knoten
        elif origin == "internet" and segs["internet"] == n_inet and len(g["src"]) >= 2:
            cause = "line"  # alles hinter dem Router gleichzeitig weg, Router da
        out.append(
            {"cause": cause, "from": g["from"], "until": g["until"], "names": [s["name"] for s in g["src"]]}
        )
    for s in lan:
        for o in s["outages"]:
            out.append({"cause": "lan_device", "from": o[0], "until": o[1], "names": [s["name"]]})
    out.sort(key=lambda e: e["from"])
    return out


# --------------------------------------------------------------------------- #
# Auswertung
# --------------------------------------------------------------------------- #


class Case:
    """Sammelt Indizien, Entlastungen und Folgen."""

    def __init__(self) -> None:
        self.evidence: dict[str, list[dict]] = defaultdict(list)
        self.subjects: dict[str, list[str]] = defaultdict(list)
        self.cleared: list[dict] = []
        self.affected: dict[str, str] = {}
        self.notes: list[dict] = []

    def add(self, cause: str, p: float, text: str, *, when: str = "now", subject: str = "") -> None:
        self.evidence[cause].append({"p": p, "text": text, "when": when})
        if subject and subject not in self.subjects[cause]:
            self.subjects[cause].append(subject)

    def ok(self, segment: str, text: str) -> None:
        self.cleared.append({"segment": segment, "text": text})

    def note(self, segment: str, text: str) -> None:
        self.notes.append({"segment": segment, "text": text})

    def score(self, cause: str) -> tuple[float, float]:
        """→ (kumuliert, nur aus der aktuellen Messung). Der Verlauf trägt höchstens
        ``_HISTORY_CAP`` bei: viele alte Auffälligkeiten sind kein Beweis."""
        rest = {"now": 1.0, "history": 1.0}
        for e in self.evidence.get(cause, []):
            rest[e["when"]] *= 1 - e["p"]
        return 1 - rest["now"] * max(rest["history"], 1 - _HISTORY_CAP), 1 - rest["now"]


def diagnose(d: dict) -> dict:
    """Wertet alle Messdaten eines Laufs aus. Aufbau von ``d`` siehe ``fault_service.collect``."""
    c = Case()
    th = d["thresholds"]
    own = d.get("own") or {}
    targets = []
    for t in d.get("targets") or []:
        q = quality(t.get("idle"), limits_for(t["role"], th))
        tcp = t.get("tcp")
        # ICMP gesperrt, Dienst erreichbar: kein Ausfall.
        blocked = q["level"] == 3 and bool(tcp and tcp["ok"])
        if blocked:
            q = {"level": 0, "kinds": [], "text": "beantwortet keine Pings, TCP-Port erreichbar"}
        targets.append({**t, **q, "ping": t.get("idle"), "blocked": blocked})

    def role(*names: str) -> list[dict]:
        return [t for t in targets if t["role"] in names and t["level"] is not None]

    gw = next(iter(role("gateway")), None)
    prov = next(iter(role("provider")), None)
    refs = role("reference")
    lan = role("switch", "lan", "wlan")
    bad_refs = [t for t in refs if t["level"]]
    inet_down = bool(refs) and all(t["level"] == 3 for t in refs)
    inet_bad = bool(refs) and len(bad_refs) * 2 > len(refs)

    from app.services import fault_probes  # baut auf diesem Modul auf

    probes = fault_probes.views(d)
    witness = fault_probes.healthy_witness(probes, own)

    _own_link(c, own)
    _layer2(c, d.get("l2") or {}, gw, own)
    _switch_ports(c, d.get("switches") or [])

    # --- LAN-Geräte und Router -------------------------------------------------
    bad_lan = [t for t in lan if t["level"]]
    good_lan = [t for t in lan if not t["level"]]
    gw_bad = bool(gw and gw["level"] and seen_behind(gw, [t["ping"] for t in refs]))
    if gw and gw["level"] == 3 and inet_down:
        gw_bad = True
    # Eine Probe am selben Router hatte zur selben Zeit keine Störung: dann liegt es an diesem Anschluss.
    own_only = witness is not None and (gw_bad or inet_bad)
    if own_only and witness:
        gw_bad = False
        c.add(
            "own_link",
            0.5 if good_lan else 0.85,
            f"Von {witness['name']} aus sind Router und Internet zur selben Zeit in Ordnung – gestört ist nur der "
            "Weg vom Messgerät aus.",
        )
        c.affected.update(
            dict.fromkeys(
                ("router", "line", "internet"), "nur vom Messgerät aus gestört, nicht im übrigen Netz"
            )
        )
    if gw and gw["level"] and not gw_bad and not own_only:
        c.note(
            "router",
            f"Router: {gw['text']} – das Internet dahinter ist nicht im gleichen Maß betroffen. "
            "Der Router beantwortet Pings nur nachrangig bzw. gar nicht; das ist kein Fehler.",
        )
    common_lan = gw_bad and bool(bad_lan) and not good_lan
    if own and not own.get("gateway"):
        c.add(
            "lan",
            0.75,
            "Das Messgerät hat keinen Router (keine Default-Route) – DHCP oder Verkabelung prüfen.",
        )
    if common_lan:
        assert gw is not None
        c.add(
            "lan",
            0.8,
            f"Router ({gw['text']}) und alle {len(bad_lan)} LAN-Vergleichsziele sind gleichzeitig gestört – "
            "die Ursache liegt auf dem gemeinsamen Weg.",
        )
        c.add(
            "own_link",
            0.35,
            "Alle Ziele im LAN sind betroffen; auch der Anschluss des Messgeräts kommt in Frage.",
        )
        c.affected["router"] = "Folge der Störung im LAN"
    elif gw_bad:
        assert gw is not None
        if good_lan:
            c.add(
                "router",
                0.9 if gw["level"] >= 2 else 0.6,
                f"Router: {gw['text']}, während {_names(good_lan)} im LAN einwandfrei antwortet.",
            )
        else:
            p = 0.6 if gw["level"] >= 2 else 0.4
            c.add("router", p, f"Router im eigenen Netz: {gw['text']}.")
            c.add("lan", p, f"Schon der Weg bis zum Router ist gestört: {gw['text']}.")
    if not common_lan and not (own_only and not good_lan):
        for t in bad_lan:
            if t.get("probe_id") and any(p["id"] == t["probe_id"] for p in probes):
                continue  # wird mit den Messwerten der Probe selbst bewertet (fault_probes)
            if t["role"] == "switch" and t["level"] < 3 and good_lan:
                c.note(
                    "lan",
                    f"Switch {t['name']}: {t['text']}. Switches beantworten Pings nachrangig; "
                    "andere LAN-Ziele sind in Ordnung.",
                )
                continue
            fine = [
                p["name"]
                for p in probes
                if p["kind"] == "lan"
                and any(r["key"] == f"t:{t['id']}" and r["level"] == 0 for r in p["rows"])
            ]
            if fine:
                c.add(
                    "lan",
                    0.5,
                    f"{t['name']} ({t['host']}): {t['text']}, von {fine[0]} aus zur selben Zeit einwandfrei – das Gerät "
                    "ist in Ordnung, betroffen ist die Strecke zwischen Messgerät und Gerät.",
                )
                continue
            cause = "wlan" if t["role"] == "wlan" else "lan_device"
            c.add(
                cause,
                0.6 if t["level"] >= 2 else 0.4,
                f"{t['name']} ({t['host']}): {t['text']}.",
                subject=t["name"],
            )
    upstream_bad = common_lan or gw_bad or own_only

    if gw and not gw["level"]:
        c.ok("router", f"Router {gw['host']}: {gw['text']}.")
    if good_lan and not common_lan:
        c.ok("lan", f"{_names(good_lan)}: ohne Auffälligkeit ({good_lan[0]['text']}).")

    # --- Internetanschluss und Internet ------------------------------------------
    if inet_bad and own_only:
        pass
    elif inet_bad and upstream_bad:
        c.affected["line"] = c.affected["internet"] = "Folge der Störung davor"
    elif inet_bad:
        worst = max(bad_refs, key=lambda t: t["level"])
        what = (
            "Keine Internet-Referenz erreichbar"
            if inet_down
            else f"Internet-Referenzen gestört ({worst['text']})"
        )
        gw_ok = bool(gw and not gw["level"])
        silent_gw = bool(gw and gw["level"] == 3)
        if silent_gw and inet_down:
            pass  # oben als gw_bad behandelt
        elif prov and prov["level"] and seen_behind(prov, [t["ping"] for t in refs]):
            c.add(
                "line",
                0.9 if worst["level"] >= 2 else 0.6,
                f"{what}; bereits der erste Knoten des Providers ({prov['host']}): {prov['text']}"
                + (", der Router davor ist in Ordnung." if gw_ok else "."),
            )
        elif prov and prov["level"] == 0:
            c.add(
                "internet",
                0.75 if worst["level"] >= 2 else 0.5,
                f"{what}, der erste Knoten des Providers ({prov['host']}) antwortet dagegen einwandfrei.",
            )
            c.ok("line", f"Provider-Knoten {prov['host']}: {prov['text']}.")
        else:
            p = 0.9 if inet_down else 0.7 if worst["level"] >= 2 else 0.5
            c.add("line", p, f"{what}" + (", der Router davor ist in Ordnung." if gw_ok else "."))
    elif refs:
        for t in bad_refs:
            c.add(
                "internet", 0.25, f"Nur {t['name']} ({t['host']}) auffällig: {t['text']}.", subject=t["name"]
            )
        good = [t for t in refs if not t["level"]]
        c.ok("internet", f"{len(good)} von {len(refs)} Internet-Referenzen in Ordnung ({good[0]['text']}).")
        c.ok("line", "Der Anschluss leitet den Verkehr ohne Auffälligkeit weiter.")
    base_bad = upstream_bad or inet_bad

    _path(c, d.get("path") or {})
    _load(c, d, gw, refs, base_bad)
    _speed(c, d, own)
    _dns(c, d.get("dns") or [], inet_bad)
    sites = {p["id"]: p for p in probes if p["kind"] == "remote"}
    _vpn(c, role("vpn"), role("vpn_peer"), upstream_bad, inet_bad, sites)
    _services(c, role("service"), upstream_bad, inet_bad)
    if own_only:
        where = "own"
    elif common_lan:
        where = "lan"
    elif gw_bad:
        where = "router"
    elif inet_bad:
        where = "internet" if c.evidence.get("internet") else "line"
    else:
        where = None
    fault_probes.assess(c, d, probes, master_bad=where)
    _history(c, d.get("history") or {})
    return _verdict(c, d, targets)


def _names(ts: list[dict], n: int = 3) -> str:
    names = [t["name"] for t in ts]
    return ", ".join(names[:n]) + (f" und {len(names) - n} weitere" if len(names) > n else "")


def _own_link(c: Case, own: dict) -> None:
    if not own:
        return
    bad = False
    speed = own.get("speed_mbps")
    if own.get("duplex") == "half":
        bad = True
        c.add(
            "own_link",
            0.85,
            "Der Anschluss läuft nur im Halbduplex – Kollisionen und Paketverlust unter Last.",
        )
    if speed and speed < 1000:
        bad = True
        c.add(
            "own_link",
            0.7 if speed <= 10 else 0.25,
            f"Der Anschluss läuft nur mit {speed} Mbit/s – bei Gigabit-Geräten meist Kabel oder Dose (Ader unterbrochen).",
        )
    if own.get("errors_delta"):
        bad = True
        c.add(
            "own_link",
            0.75,
            f"{own['errors_delta']} Übertragungsfehler am Netzwerkanschluss während der Messung.",
        )
    elif (own.get("errors_total") or 0) >= 100:
        c.add(
            "own_link",
            0.2,
            f"{own['errors_total']} Übertragungsfehler am Netzwerkanschluss seit dem Systemstart.",
        )
    if own.get("carrier_delta"):
        bad = True
        c.add("own_link", 0.8, "Die Netzwerkverbindung des Messgeräts ist während der Messung abgerissen.")
    if not bad and (speed or own.get("errors_total") is not None):
        txt = f"{speed} Mbit/s, " if speed else ""
        dup = {"full": "Vollduplex, "}.get(own.get("duplex") or "", "")
        c.ok(
            "own",
            f"Anschluss {own.get('iface') or ''}: {txt}{dup}keine Übertragungsfehler während der Messung.",
        )


def _layer2(c: Case, l2: dict, gw: dict | None, own: dict) -> None:
    bpps = l2.get("broadcast_pps")
    if bpps is not None:
        if bpps >= 1000:
            c.add(
                "lan_loop",
                0.9,
                f"{fmt('num', round(bpps))} Broadcasts pro Sekunde – typisch für eine Schleife.",
            )
        elif bpps >= 100:
            c.add("lan_loop", 0.5, f"Ungewöhnlich viele Broadcasts: {fmt('num', round(bpps))} pro Sekunde.")
        else:
            c.ok(
                "lan",
                f"Broadcast-Last normal ({fmt('num', round(bpps, 1))} pro Sekunde), keine Schleife erkennbar.",
            )
    tc = l2.get("stp_changes") or 0
    if tc >= 3:
        c.add(
            "lan_loop",
            0.5,
            f"{tc} Topologieänderungen (Spanning Tree) während der Messung – ein Uplink ist instabil.",
        )
    elif tc:
        c.add("lan_loop", 0.2, "Eine Topologieänderung (Spanning Tree) während der Messung.")
    for dup in l2.get("duplicate_ips") or []:
        is_gw = bool(own.get("gateway")) and dup["ip"] == own.get("gateway")
        c.add(
            "lan_ip",
            0.9 if is_gw else 0.7,
            f"{dup['ip']}{' (Router!)' if is_gw else ''} wird von mehreren Geräten benutzt: {', '.join(dup['macs'][:4])}.",
            subject=dup["ip"],
        )


def _switch_ports(c: Case, switches: list[dict]) -> None:
    for sw in switches:
        if sw.get("error"):
            c.note("lan", f"Switch {sw['name']}: SNMP-Abfrage nicht möglich ({sw['error']}).")
            continue
        bad = False
        for p in sw.get("ports") or []:
            label = f"{sw['name']} Port {p['name']}" + (f" ({p['alias']})" if p.get("alias") else "")
            if p.get("errors_delta"):
                bad = True
                c.add(
                    "lan_port",
                    0.85,
                    f"{label}: {p['errors_delta']} neue Fehler während der Messung.",
                    subject=label,
                )
            if p.get("up") and p.get("duplex") == "half":
                bad = True
                c.add("lan_port", 0.7, f"{label}: läuft im Halbduplex.", subject=label)
            if (p.get("discards_delta") or 0) >= 50:
                bad = True
                c.add(
                    "lan_port",
                    0.4,
                    f"{label}: {p['discards_delta']} verworfene Pakete während der Messung (Port überlastet).",
                    subject=label,
                )
        worst = max(sw.get("ports") or [], key=lambda p: p.get("errors_total") or 0, default=None)
        if not bad and worst and (worst.get("errors_total") or 0) >= 1000:
            bad = True
            label = f"{sw['name']} Port {worst['name']}"
            c.add(
                "lan_port",
                0.25,
                f"{label}: {worst['errors_total']} Fehler seit dem Start des Switches.",
                subject=label,
            )
        if not bad:
            up = sum(1 for p in sw.get("ports") or [] if p.get("up"))
            c.ok("lan", f"Switch {sw['name']}: {up} aktive Ports ohne neue Fehler.")


def _path(c: Case, path: dict) -> None:
    if (path.get("private_hops") or 0) >= 2:
        c.note(
            "router",
            f"Vor dem Provider liegen {path['private_hops']} Router mit privater Adresse (Router-Kaskade / "
            "doppeltes NAT) – häufig Ursache für VPN- und Telefonieprobleme.",
        )
    if path.get("cgnat"):
        c.note(
            "line",
            "Der Provider setzt CGNAT ein (100.64.0.0/10): Es gibt keine eigene öffentliche IPv4-Adresse, "
            "eingehende Verbindungen und manche VPNs funktionieren nicht.",
        )


def _load(c: Case, d: dict, gw: dict | None, refs: list[dict], base_bad: bool) -> None:
    """Latenzanstieg während des Speedtests (Pufferüberlauf am Engpass)."""

    def delta(t: dict) -> float | None:
        a, b = t.get("idle") or {}, t.get("load") or {}
        return b["avg"] - a["avg"] if a.get("avg") is not None and b.get("avg") is not None else None

    deltas = [x for x in (delta(t) for t in refs) if x is not None]
    if not deltas:
        return
    rise = min(deltas)
    gw_rise = (delta(gw) if gw else None) or 0.0
    if rise > 60:
        txt = f"Unter Volllast steigt die Latenz ins Internet um {fmt('ms', round(rise, 1))}"
        if gw_rise >= 0.5 * rise:
            c.add(
                "router",
                0.4,
                f"{txt}; der Stau entsteht bereits bis zum Router (+{fmt('ms', round(gw_rise, 1))}).",
            )
        else:
            c.add(
                "line_load",
                0.6 if rise > 200 else 0.35,
                f"{txt} – Telefonie und Video leiden, sobald die Leitung voll ist.",
            )
    elif not base_bad:
        c.ok("line", f"Latenz bleibt auch unter Volllast stabil (+{fmt('ms', round(max(rise, 0), 1))}).")


def _speed(c: Case, d: dict, own: dict) -> None:
    sp = d.get("speed")
    if not sp or not sp.get("ok"):
        return
    exp = d.get("expected") or {}
    port = own.get("speed_mbps")
    fine = []
    for key, label in (("down", "Download"), ("up", "Upload")):
        want, got = exp.get(key), sp.get(key)
        if not want or got is None:
            continue
        share = got / want * 100
        txt = f"{label} {fmt('mbps', got)} statt vereinbarter {fmt('mbps', want)} ({fmt('pct', round(share, 1))})"
        if share >= 80:
            fine.append(f"{label} {fmt('mbps', got)} ({fmt('pct', round(share, 1))} des Vertragswerts)")
        elif port and port < want and got > 0.8 * port:
            c.add(
                "own_link",
                0.5,
                f"{txt} – begrenzt durch den Anschluss des Messgeräts mit {port} Mbit/s, nicht durch den Provider.",
            )
        else:
            c.add("line_speed", 0.7 if share < 50 else 0.45, f"{txt}.")
    if fine:
        c.ok("line", "; ".join(fine) + ".")


def _dns(c: Case, servers: list[dict], inet_bad: bool) -> None:
    if not servers:
        return
    local = [s for s in servers if not s["public"]]
    public = [s for s in servers if s["public"]]
    public_ok = any(not s["failed"] for s in public)
    for s in local:
        name = f"DNS-Server {s['server']}"
        if s["failed"]:
            if inet_bad and not public_ok:
                c.affected["dns"] = "Folge der gestörten Internetverbindung"
                continue
            p = 0.85 if s["failed"] == s["n"] else 0.6
            extra = ", öffentliche DNS-Server antworten dagegen" if public_ok else ""
            c.add(
                "dns",
                p,
                f"{name}: {s['failed']} von {s['n']} Anfragen ohne Ergebnis{extra}.",
                subject=s["server"],
            )
        elif (s["avg_ms"] or 0) > 200:
            c.add("dns", 0.45, f"{name} antwortet langsam (ø {fmt('ms', s['avg_ms'])}).", subject=s["server"])
        else:
            c.ok("dns", f"{name}: alle {s['n']} Anfragen beantwortet (ø {fmt('ms', s['avg_ms'])}).")


def _vpn(
    c: Case, inner: list[dict], peers: list[dict], upstream_bad: bool, inet_bad: bool, sites: dict[int, dict]
) -> None:
    bad = [t for t in inner if t["level"]]
    good = [t for t in inner if not t["level"]]
    bad_peer = [t for t in peers if t["level"]]
    if bad and (upstream_bad or inet_bad):
        c.affected["vpn"] = "Folge der Störung davor"
        return
    # Steht am anderen Standort eine Probe, ist bekannt, ob dort das Internet funktioniert.
    for t in list(bad):
        site = sites.get(t.get("probe_id") or 0)
        if site is None or site["inet"] is None:
            continue
        bad.remove(t)
        if not site["inet"]:
            c.add(
                "vpn",
                0.9 if t["level"] >= 2 else 0.6,
                f"{t['name']} ({t['host']}): {t['text']}, obwohl die Internetanschlüsse beider Standorte in "
                "Ordnung sind.",
            )
        # sonst: fault_probes meldet die Störung am entfernten Standort
    if bad and good:
        for t in bad:
            c.add(
                "vpn_remote",
                0.5,
                f"{t['name']} ({t['host']}): {t['text']}; andere Ziele im VPN sind in Ordnung.",
                subject=t["name"],
            )
    elif bad:
        worst = max(bad, key=lambda t: t["level"])
        what = f"{_names(bad)}: {worst['text']}"
        if bad_peer:
            c.add(
                "vpn_remote",
                0.8,
                f"{what}; auch die Gegenstelle {bad_peer[0]['host']} ist gestört ({bad_peer[0]['text']}), "
                "das übrige Internet nicht.",
            )
        elif peers:
            c.add(
                "vpn",
                0.9 if worst["level"] >= 2 else 0.6,
                f"{what}, obwohl die Gegenstelle {peers[0]['host']} über das Internet einwandfrei erreichbar ist.",
            )
        else:
            c.add("vpn", 0.7 if worst["level"] >= 2 else 0.5, f"{what}, während das Internet in Ordnung ist.")
    elif bad_peer:
        c.note(
            "vpn",
            f"Gegenstelle {bad_peer[0]['host']}: {bad_peer[0]['text']} – Ziele im VPN sind davon nicht betroffen.",
        )
    if good:
        c.ok("vpn", f"{_names(good)}: {good[0]['text']}.")
    for t in good:
        mtu = t.get("mtu")
        if mtu and t.get("ping") and t["ping"]["recv"]:
            if not mtu["ok"]:
                c.add(
                    "vpn_mtu",
                    0.4,
                    f"{t['name']}: kleine Pakete kommen an, größere mit „nicht fragmentieren“ nicht.",
                    subject=t["name"],
                )
            elif mtu["path_mtu"] < 1280:
                c.add("vpn_mtu", 0.4, f"{t['name']}: Pfad-MTU nur {mtu['path_mtu']} Byte.", subject=t["name"])


def _services(c: Case, services: list[dict], upstream_bad: bool, inet_bad: bool) -> None:
    for t in services:
        tcp = t.get("tcp")
        failed = bool(tcp and tcp["failed"])
        if not t["level"] and not failed:
            c.ok("service", f"{t['name']}: {t['text']}" + (f", Port {t['port']} erreichbar." if tcp else "."))
            continue
        local = t.get("scope") == "lan"
        if upstream_bad or (inet_bad and not local):
            c.affected["service"] = "Folge der Störung davor"
            continue
        if failed and tcp is not None:
            n = tcp["failed"] + tcp["ok"]
            if tcp["ok"]:
                c.add(
                    "service",
                    0.5,
                    f"{t['name']}: {tcp['failed']} von {n} Verbindungen zu Port {t['port']} fehlgeschlagen.",
                    subject=t["name"],
                )
            elif t["level"] == 3:
                c.add(
                    "service",
                    0.65,
                    f"{t['name']} ({t['host']}) ist weder per Ping noch auf Port {t['port']} erreichbar.",
                    subject=t["name"],
                )
            else:
                c.add(
                    "service",
                    0.85,
                    f"{t['name']}: Server antwortet, Port {t['port']} aber nicht.",
                    subject=t["name"],
                )
        else:
            c.add(
                "service",
                0.45,
                f"{t['name']} ({t['host']}): {t['text']}, während der Weg davor in Ordnung ist.",
                subject=t["name"],
            )


def _history(c: Case, h: dict) -> None:
    """Gespeicherte Messungen der letzten Stunden/Tage einbeziehen."""
    items = h.get("items") or []
    rank = {"critical": 2, "warning": 1}
    inet = [i for i in items if i["segment"] == "internet"]
    inet_fine = any(not rank.get(i["severity"]) for i in inet)
    worst_by_seg: dict[str, int] = {}
    for i in items:
        if i.get("independent") or i.get("device") or i.get("always_down"):
            continue
        worst_by_seg[i["segment"]] = max(worst_by_seg.get(i["segment"], 0), rank.get(i["severity"], 0))
    used: Counter = Counter()
    for i in sorted(items, key=lambda x: -rank.get(x["severity"], 0)):
        sev = rank.get(i["severity"], 0)
        seg = i["segment"]
        if not sev:
            continue
        if seg in ("router", "line") and inet_fine and not i.get("independent"):
            continue  # beantwortet Pings nur nachrangig
        upstream = max(
            (
                v
                for s, v in worst_by_seg.items()
                if _PATH_ORDER[s] < _PATH_ORDER[seg] and not (s in ("router", "line") and inet_fine)
            ),
            default=0,
        )
        if upstream >= sev and not i.get("independent"):
            continue  # Folge eines Problems weiter vorn
        cause = i.get("cause") or ("lan_device" if i.get("device") else _DEFAULT_CAUSE[seg])
        if used[cause] >= 3:
            continue
        used[cause] += 1
        # Schwach: LAN-Geräte dürfen aus sein, nie erreichbare Ziele sind meist gesperrt oder falsch
        # eingetragen, und ein einzelnes Internet-Ziel sagt wenig, wenn andere in Ordnung sind.
        weak = i.get("device") or i.get("always_down") or (seg == "internet" and inet_fine)
        p = 0.15 if weak else 0.45 if sev == 2 else 0.25
        c.add(cause, p, f"{i['label']}: {i['text']}", when="history")

    groups: dict[str, list[dict]] = defaultdict(list)
    for o in h.get("outages") or []:
        groups[o["cause"]].append(o)
    for cause, evs in groups.items():
        total = sum(o["until"] - o["from"] for o in evs)
        names = sorted({n for o in evs for n in o["names"]})
        n = len(evs)
        # Ein einzelnes LAN-Gerät darf aus sein (PC über Nacht).
        p = 0.15 if cause == "lan_device" else 0.7 if n >= 3 or total >= 600 else 0.5
        c.add(
            cause,
            p,
            f"{n} {'Ausfall' if n == 1 else 'Ausfälle'} im Zeitraum, zusammen {fmt_duration(total)}, "
            f"mit Ursprung in diesem Abschnitt (gemessen an {', '.join(names[:3])}{' …' if len(names) > 3 else ''}).",
            when="history",
        )
    for i in h.get("incidents") or []:
        c.add(i["cause"], 0.45 if i["minutes"] >= 10 or i["count"] >= 3 else 0.25, i["text"], when="history")


def _verdict(c: Case, d: dict, targets: list[dict]) -> dict:
    suspects: list[dict] = []
    for cause, evs in c.evidence.items():
        seg, title, actions = CAUSES[cause]
        score, now = c.score(cause)
        subj = c.subjects.get(cause) or []
        if subj:
            title += ": " + ", ".join(subj[:3]) + (" …" if len(subj) > 3 else "")
        suspects.append(
            {
                "cause": cause,
                "segment": seg,
                "segment_label": SEGMENTS[seg],
                "title": title,
                "score": round(score, 3),
                "score_now": round(now, 3),
                "confidence": confidence(score),
                "level": "fail" if score >= _FAIL_SCORE else "warn" if score >= _WARN_SCORE else "info",
                "current": any(e["when"] == "now" for e in evs),
                "evidence": [
                    {"text": e["text"], "when": e["when"], "strong": e["p"] >= 0.6}
                    for e in sorted(evs, key=lambda e: (e["when"] != "now", -e["p"]))
                ],
                "actions": list(actions),
            }
        )
    # Was gerade klar gemessen wird, steht vor allem, was nur im Verlauf auffiel.
    suspects.sort(key=lambda s: (s["score_now"] < _FAIL_SCORE, -s["score"], _PATH_ORDER[s["segment"]]))

    measured = {ROLE_SEGMENT[t["role"]] for t in targets if t["level"] is not None}
    measured |= {x["segment"] for x in c.cleared}
    segments = []
    for key, label in SEGMENTS.items():
        own_s = [s for s in suspects if s["segment"] == key and s["level"] != "info"]
        if own_s:
            status, text = own_s[0]["level"], own_s[0]["title"]
            if not own_s[0]["current"]:
                text += " (nur im Verlauf)"
        elif key in c.affected:
            status, text = "info", c.affected[key]
        elif key in measured:
            status, text = (
                "ok",
                next((x["text"] for x in c.cleared if x["segment"] == key), "keine Auffälligkeit"),
            )
        else:
            status, text = "nodata", "nicht geprüft"
        segments.append({"key": key, "label": label, "status": status, "text": text})

    relevant = [s for s in suspects if s["level"] != "info"]
    if not measured and not suspects:
        level, headline = "warn", "Keine Messwerte – die Messung konnte nicht ausgeführt werden"
    elif not relevant:
        level, headline = "ok", "Kein Fehler nachweisbar – alle geprüften Abschnitte sind unauffällig"
    else:
        top = relevant[0]
        level = top["level"]
        headline = f"{top['confidence'].capitalize()}: {top['title']}"
        if not top["current"]:
            headline += " (aktuell unauffällig, aber im Verlauf aufgetreten)"
    return {
        "level": level,
        "headline": headline,
        "suspects": suspects,
        "segments": segments,
        "cleared": c.cleared,
        "notes": c.notes,
        "gaps": _gaps(d, targets),
        "targets": [
            {"id": t["id"], "level": t["level"], "text": t["text"], "blocked": t["blocked"]} for t in targets
        ],
    }


def _gaps(d: dict, targets: list[dict]) -> list[str]:
    """Was die Eingrenzung schärfer machen würde (bewusst sichtbar, auch im Bericht)."""
    roles = {t["role"] for t in targets}
    out = list(d.get("warnings") or [])
    if not roles & {"switch", "lan", "wlan"}:
        out.append(
            "Kein Vergleichsgerät im LAN angegeben: Fehler am Switch und am Router lassen sich dadurch nicht sicher trennen."
        )
    if "switch" in roles and not d.get("switches"):
        out.append("Switches ohne SNMP geprüft: Portfehler (Kabel, Duplex) wurden nicht ausgelesen.")
    for p in d.get("probes") or []:
        if p.get("error"):
            out.append(f"Messpunkt {p['name']} nicht ausgewertet: {p['error']}.")
        elif (p.get("throughput") or {}).get("error"):
            out.append(f"Durchsatz zu {p['name']} nicht gemessen: {p['throughput']['error']}.")
    if "vpn" not in roles:
        out.append("Kein Ziel hinter einem VPN angegeben: VPN nicht geprüft.")
    elif "vpn_peer" not in roles and not any(p["kind"] == "remote" for p in d.get("probes") or []):
        out.append(
            "Öffentliche Adresse der VPN-Gegenstelle nicht angegeben: Tunnel und Anschluss der Gegenseite nicht getrennt prüfbar."
        )
    if not d.get("speed"):
        out.append("Ohne Speedtest gemessen: Verhalten unter Last und Bandbreite nicht geprüft.")
    if not (d.get("history") or {}).get("items"):
        out.append(
            "Keine gespeicherten Messungen im Zeitraum: sporadische Fehler sind nur mit einer Dauerüberwachung erkennbar."
        )
    return out

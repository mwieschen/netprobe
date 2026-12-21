"""Fehlersuche mit mehreren Messpunkten (rein, ohne IO).

Jede Probe misst dieselbe Zeitspanne wie der Master. Dadurch lässt sich eine Störung nicht nur einem
Abschnitt, sondern einem **Ort** zuordnen:

* Nur der Master ist betroffen, eine Probe im selben Netz nicht → Anschluss des Masters.
* Nur eine Probe ist betroffen → Strecke zu dieser Probe (Switch, Uplink, Kabel).
* Alle sind betroffen → gemeinsamer Abschnitt; der Verdacht wird erhärtet.
* Probe an einem anderen Standort: Internet dort und Tunnel werden getrennt bewertet.

Aufgerufen aus ``fault_analysis.diagnose``; Eingabe ist ``data["probes"]`` (``fault_service.collect``).
"""

from __future__ import annotations

import ipaddress

from app.services.fault_analysis import Case, limits_for, quality, seen_behind
from app.services.report_spec import fmt


def views(d: dict) -> list[dict]:
    """Probes mit bewerteten Zielen: ``gw``, ``master``, ``refs`` und daraus ``inet`` (0 gut, 1 gestört)."""
    out = []
    for p in d.get("probes") or []:
        if p.get("error"):
            continue
        rows = []
        for t in p.get("targets") or []:
            lan_pair = t["role"] in ("master", "peer") and p["kind"] == "lan" and t.get("near", True)
            lim_role = "lan" if lan_pair else t["role"]
            q = quality(t.get("idle"), limits_for(lim_role, d["thresholds"]))
            if q["level"] == 3 and (t.get("tcp") or {}).get("ok"):
                q = {"level": 0, "kinds": [], "text": "beantwortet keine Pings, TCP-Port erreichbar"}
            rows.append({**t, **q, "ping": t.get("idle")})
        measured = [r for r in rows if r["level"] is not None]
        refs = [r for r in measured if r["role"] == "reference"]
        bad = [r for r in refs if r["level"]]
        gw = next((r for r in measured if r["role"] == "gateway"), None)
        # Wie beim Master: ein Router, der nur Pings nachrangig beantwortet, ist nicht gestört.
        gw_bad = bool(gw and gw["level"] and seen_behind(gw, [r["ping"] for r in refs]))
        out.append(
            {
                **p,
                "rows": rows,
                "gw": gw,
                "gw_bad": gw_bad,
                "master": next((r for r in measured if r["role"] == "master"), None),
                "refs": refs,
                "inet": None if not refs else int(len(bad) * 2 > len(refs)),
                "inet_text": max(refs, key=lambda r: r["level"])["text"] if refs else "",
            }
        )
    return out


def _same_net(p: dict, own: dict) -> bool:
    def nets(o: dict) -> list:
        return [ipaddress.ip_interface(a).network for a in o.get("addresses") or []]

    return any(a.version == b.version and a.overlaps(b) for a in nets(p["own"]) for b in nets(own))


def healthy_witness(vs: list[dict], own: dict) -> dict | None:
    """Probe am selben Router, von der aus Router und Internet zur selben Zeit in Ordnung waren."""
    return next(
        (
            p
            for p in vs
            if p["kind"] == "lan"
            and own.get("gateway")
            and p["own"].get("gateway") == own["gateway"]
            and p["inet"] == 0
            and not p["gw_bad"]
        ),
        None,
    )


def assess(c: Case, d: dict, vs: list[dict], *, master_bad: str | None) -> None:
    """Indizien aus allen Probes. ``master_bad``: ``"own"`` (nur der Master betroffen), ``"lan"``,
    ``"router"``, ``"line"``, ``"internet"`` oder ``None`` (beim Master alles in Ordnung)."""
    own = d.get("own") or {}
    for p in vs:
        if p["kind"] == "lan":
            _lan_probe(c, p, own, master_bad)
        else:
            _remote_probe(c, p, d, master_bad)
    _lan_throughput(c, [p for p in vs if p["kind"] == "lan"], own)


def _branch(c: Case, p: dict, strength: float, text: str) -> None:
    c.add("lan_branch", strength, f"{p['name']}: {text}", subject=p["name"])


def _lan_probe(c: Case, p: dict, own: dict, master_bad: str | None) -> None:
    name, link = p["name"], p["own"]
    if link.get("duplex") == "half":
        _branch(c, p, 0.85, "Anschluss läuft nur im Halbduplex.")
    if link.get("errors_delta"):
        _branch(c, p, 0.75, f"{link['errors_delta']} Übertragungsfehler am Anschluss während der Messung.")
    if link.get("carrier_delta"):
        _branch(c, p, 0.8, "die Netzwerkverbindung ist während der Messung abgerissen.")
    if link.get("speed_mbps") and link["speed_mbps"] < 1000:
        _branch(c, p, 0.25, f"Anschluss läuft nur mit {link['speed_mbps']} Mbit/s.")

    gw, pair = p["gw"], p["master"]
    if master_bad is None:
        if p["gw_bad"] and gw:
            _branch(
                c,
                p,
                0.85 if gw["level"] >= 2 else 0.55,
                f"schon der Router ist gestört ({gw['text']}), vom Messgerät aus zur selben Zeit nicht.",
            )
        elif p["inet"]:
            _branch(
                c,
                p,
                0.4,
                f"Internet gestört ({p['inet_text']}), vom Messgerät aus nicht – Strecke dorthin oder "
                "eigene Firewallregel für dieses Netz.",
            )
        elif pair and pair["level"] and pair["level"] < 3:
            _branch(c, p, 0.5, f"Verbindung zum Messgerät: {pair['text']}.")
        elif p["inet"] == 0:
            c.ok("lan", f"Messpunkt {name}: Router und Internet in Ordnung ({p['refs'][0]['text']}).")
    elif master_bad == "own":
        if p["inet"] == 0:
            c.ok("line", f"Von {name} aus sind Router und Internet zur selben Zeit in Ordnung.")
    elif master_bad in ("line", "internet") and p["inet"]:
        c.add(
            master_bad, 0.5, f"Auch von {name} aus ist das Internet gleichzeitig gestört ({p['inet_text']})."
        )
    elif master_bad in ("router", "lan") and p["gw_bad"] and gw:
        # Kommt der Master trotzdem sauber zur Probe, liegt es nicht am LAN dazwischen.
        clean = bool(pair and pair["level"] == 0)
        cause = "router" if clean else master_bad
        tail = ", die Verbindung zwischen beiden Messpunkten nicht" if clean else ""
        c.add(cause, 0.6, f"Auch von {name} aus ist der Router gestört ({gw['text']}){tail}.")

    if link.get("gateway") and own.get("gateway") and _same_net(p, own) and link["gateway"] != own["gateway"]:
        c.add(
            "lan_dhcp",
            0.65,
            f"{name} benutzt im selben Netz den Router {link['gateway']}, das Messgerät {own['gateway']}.",
        )
    _probe_layer2(c, p, own)
    _probe_dns(c, p, master_bad)


def _probe_layer2(c: Case, p: dict, own: dict) -> None:
    l2 = p.get("l2") or {}
    bpps = l2.get("broadcast_pps") or 0
    if bpps >= 100:
        c.add(
            "lan_loop",
            0.8 if bpps >= 1000 else 0.45,
            f"Messpunkt {p['name']}: {fmt('num', round(bpps))} Broadcasts pro Sekunde.",
        )
    if (l2.get("stp_changes") or 0) >= 3:
        c.add(
            "lan_loop",
            0.4,
            f"Messpunkt {p['name']}: {l2['stp_changes']} Topologieänderungen (Spanning Tree).",
        )
    # Im selben Netz sieht auch der Master das ARP: nicht doppelt zählen.
    if not _same_net(p, own):
        for dup in l2.get("duplicate_ips") or []:
            c.add(
                "lan_ip",
                0.7,
                f"Messpunkt {p['name']}: {dup['ip']} wird von mehreren Geräten benutzt: {', '.join(dup['macs'][:4])}.",
                subject=dup["ip"],
            )


def _probe_dns(c: Case, p: dict, master_bad: str | None) -> None:
    servers = p.get("dns") or []
    if not any(s["public"] and not s["failed"] for s in servers):
        return  # ohne Internet sagt der Ausfall nichts über den DNS-Server
    for s in servers:
        if not s["public"] and s["failed"]:
            c.add(
                "dns",
                0.6 if s["failed"] == s["n"] else 0.4,
                f"Messpunkt {p['name']}: DNS-Server {s['server']} beantwortet {s['failed']} von {s['n']} Anfragen nicht.",
                subject=s["server"],
            )


def _rates(p: dict) -> tuple[float, float] | None:
    t = p.get("throughput") or {}
    if t.get("to_master") is None or t.get("from_master") is None:
        return None
    return t["to_master"], t["from_master"]


def _lan_throughput(c: Case, probes: list[dict], own: dict) -> None:
    """Durchsatz im LAN gegen die ausgehandelte Portgeschwindigkeit."""
    judged = []
    for p in probes:
        rates = _rates(p)
        links = [own.get("speed_mbps"), p["own"].get("speed_mbps")]
        if rates is None:
            continue
        txt = f"{fmt('mbps', rates[0])} zum Messgerät, {fmt('mbps', rates[1])} zurück"
        if not all(links):
            c.note(
                "lan", f"Durchsatz {p['name']}: {txt} (Portgeschwindigkeit unbekannt, daher ohne Bewertung)."
            )
            continue
        limit, worst = min(links), min(rates)
        judged.append((p, limit, worst, txt))
    slow = [j for j in judged if j[2] < 0.5 * j[1]]
    common = len(judged) >= 2 and len(slow) == len(judged)
    for p, limit, worst, txt in judged:
        if worst >= 0.5 * limit:
            if worst >= 0.8 * limit:
                c.ok("lan", f"Durchsatz {p['name']}: {txt}.")
            continue
        hint = (
            " – typisch für eine Teilstrecke mit nur 100 Mbit/s"
            if limit >= 1000 and 70 <= worst <= 98
            else ""
        )
        text = f"Durchsatz nur {txt}, obwohl beide Anschlüsse {limit} Mbit/s melden{hint}."
        strength = 0.7 if hint else 0.5
        if common:
            c.add("own_link", strength * 0.6, f"{p['name']}: {text} Alle Messpunkte sind betroffen.")
        else:
            _branch(c, p, strength, text)


def _remote_probe(c: Case, p: dict, d: dict, master_bad: str | None) -> None:
    """Probe an einem anderen Standort. Der Tunnel selbst (Ping Master → Probe) steht als Ziel mit Rolle
    ``vpn`` in ``data["targets"]`` und wird in ``fault_analysis`` bewertet."""
    name, pair = p["name"], p["master"]
    if p["gw_bad"]:
        c.add(
            "vpn_remote",
            0.85,
            f"Am Standort {name} ist schon der Router gestört ({p['gw']['text']}).",
            subject=name,
        )
    elif p["inet"]:
        c.add(
            "vpn_remote",
            0.85,
            f"Am Standort {name} ist das Internet gestört ({p['inet_text']}).",
            subject=name,
        )
    else:
        if p["inet"] == 0:
            c.ok("vpn", f"Standort {name}: Internetanschluss dort in Ordnung ({p['refs'][0]['text']}).")
        # Ohne direkt erreichbare Adresse (NAT) bleibt nur die Gegenrichtung.
        if pair and pair["level"] and not p.get("address") and master_bad is None and pair["level"] < 3:
            c.add(
                "vpn",
                0.6,
                f"Verbindung von {name} zum Messgerät: {pair['text']}; beide Anschlüsse in Ordnung.",
            )
    _vpn_throughput(c, p, d.get("speed"))


def _vpn_throughput(c: Case, p: dict, here: dict | None) -> None:
    rates, there = _rates(p), p.get("speed")
    if rates is None:
        return
    txt = f"VPN-Durchsatz {p['name']}: {fmt('mbps', rates[0])} hierher, {fmt('mbps', rates[1])} dorthin"
    if not (here and here.get("ok") and there and there.get("ok")):
        c.note("vpn", f"{txt} (ohne Speedtest an beiden Standorten nicht bewertbar).")
        return
    # Mehr als der langsamere der beiden Anschlüsse geht nie durch den Tunnel.
    shares = []
    for got, a, b in (
        (rates[0], there.get("up"), here.get("down")),
        (rates[1], here.get("up"), there.get("down")),
    ):
        if a and b:
            shares.append((got / min(a, b), min(a, b)))
    if not shares:
        c.note("vpn", f"{txt}.")
        return
    share, limit = min(shares)
    detail = f"{txt}; möglich wären laut Speedtest beider Standorte bis zu {fmt('mbps', round(limit, 1))}"
    if share < 0.4:
        c.add(
            "vpn_slow",
            0.7 if share < 0.2 else 0.5,
            f"{detail} ({fmt('pct', round(share * 100))}).",
            subject=p["name"],
        )
    else:
        c.ok("vpn", f"{detail}.")

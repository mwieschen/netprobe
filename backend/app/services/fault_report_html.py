"""Bericht der Fehlersuche als druckfertiges HTML (Layout und Bausteine des Kundenberichts).

Rein: rendert ausschließlich aus dem Snapshot (``fault_report.build_snapshot``). Alle dynamischen
Werte werden HTML-escaped, CSS-Klassen kommen aus fester Liste (``_cls``).
"""

from __future__ import annotations

from app.services.customer_report_html import STYLE, _cls, _e, _kv, _mark, _ml, _ts
from app.services.fault_analysis import ROLE_SEGMENT, ROLES, SEGMENTS
from app.services.report_charts import color, line_chart
from app.services.report_spec import de, fmt, fmt_duration, local

_STATUS = {
    "ok": "in Ordnung",
    "warn": "auffällig",
    "fail": "gestört",
    "info": "Folge",
    "nodata": "nicht geprüft",
}
_LEVELS = {
    0: ("ok", "in Ordnung"),
    1: ("warn", "auffällig"),
    2: ("fail", "gestört"),
    3: ("fail", "keine Antwort"),
}
_SEVERITY = {"critical": ("fail", "kritisch"), "warning": ("warn", "auffällig"), "ok": ("ok", "in Ordnung")}

_EXTRA_STYLE = """
.chain { width: 100%; border-collapse: separate; border-spacing: 4px 0; margin: 0 -4px 10px; table-layout: fixed; }
.chain td { border: 1px solid #dde3e9; border-top: 4px solid #a9b4bf; border-radius: 4px; padding: 5px 6px;
  background: #fafbfc; font-size: 9px; }
.chain td b { display: block; font-size: 8.5px; line-height: 1.25; min-height: 33px; hyphens: auto;
  overflow-wrap: anywhere; }
.chain td.ok { border-top-color: #2e9a58; } .chain td.warn { border-top-color: #c98e12; background: #fffaf0; }
.chain td.fail { border-top-color: #c23b2c; background: #fdf3f1; } .chain td.info { border-top-color: #2361a6; }
.sus { border: 1px solid #dde3e9; border-left: 4px solid #a9b4bf; border-radius: 4px; padding: 8px 11px;
  margin-bottom: 9px; page-break-inside: avoid; }
.sus.fail { border-left-color: #c23b2c; } .sus.warn { border-left-color: #c98e12; }
.sus .t { font-size: 12.5px; font-weight: 600; } .sus h3 { margin: 7px 0 2px; }
.sus ul { margin: 0; padding-left: 15px; } .sus li { margin-bottom: 2px; }
"""


def _chain(verdict: dict) -> str:
    cells = "".join(
        f'<td class="{_cls(s["status"])}"><b>{_e(s["label"])}</b>{_e(_STATUS.get(s["status"], ""))}</td>'
        for s in verdict["segments"]
    )
    return f'<table class="chain"><tr>{cells}</tr></table>'


def _suspect(i: int, s: dict) -> str:
    def items(when: str) -> str:
        return "".join(f"<li>{_e(e['text'])}</li>" for e in s["evidence"] if e["when"] == when)

    now, hist = items("now"), items("history")
    parts = [
        f'<div class="sus {_cls(s["level"])}"><div class="t">{i}. {_e(s["title"])}</div>'
        f'<div class="sub">{_e(s["segment_label"])} · Einstufung: <b>{_e(s["confidence"])}</b> · '
        f"{len(s['evidence'])} Beleg{'' if len(s['evidence']) == 1 else 'e'}</div>"
    ]
    if now:
        parts.append(f"<h3>Belege aus der aktuellen Messung</h3><ul>{now}</ul>")
    if hist:
        parts.append(f"<h3>Belege aus dem Verlauf</h3><ul>{hist}</ul>")
    parts.append(
        f"<h3>Empfohlene Schritte</h3><ul>{''.join(f'<li>{_e(a)}</li>' for a in s['actions'])}</ul></div>"
    )
    return "".join(parts)


def _list(rows: list[dict], cls: str) -> str:
    return (
        '<ul class="f">'
        + "".join(
            f'<li class="{_cls(cls)}"><b>{_e(SEGMENTS[r["segment"]])}:</b> {_e(r["text"])}</li>' for r in rows
        )
        + "</ul>"
    )


def _targets(data: dict, verdict: dict) -> str:
    by_id = {t["id"]: t for t in verdict["targets"]}
    rows = []
    for t in data["targets"]:
        p, load, v = t.get("idle") or {}, t.get("load") or {}, by_id.get(t["id"], {})
        cls, label = _LEVELS.get(v.get("level"), ("", "nicht gemessen"))
        if v.get("blocked"):
            label = "Ping gesperrt"
        tcp = t.get("tcp")
        extra = []
        if tcp:
            extra.append(f"Port {t['port']}: {tcp['ok']} von {tcp['ok'] + tcp['failed']}")
        if (t.get("mtu") or {}).get("ok"):
            extra.append(f"MTU {t['mtu']['path_mtu']}")
        rows.append(
            f'<tr class="{_cls(cls)}"><td>{_e(SEGMENTS[ROLE_SEGMENT[t["role"]]])}</td>'
            f'<td><b>{_e(t["name"])}</b><br><span class="sub">{_e(ROLES[t["role"]])} · {_e(t["host"])}</span></td>'
            f'<td class="num">{de(p["sent"]) if p.get("sent") else "–"}</td>'
            f'<td class="num">{fmt("pct", p.get("loss_pct"))}</td><td class="num">{fmt("ms", p.get("avg"))}</td>'
            f'<td class="num">{fmt("ms", p.get("max"))}</td><td class="num">{fmt("ms", p.get("jitter"))}</td>'
            f'<td class="num">{fmt("ms", load.get("avg"))}</td><td>{_e(", ".join(extra))}</td>'
            f'<td style="white-space:nowrap"><span class="dot"></span>{_e(label)}</td></tr>'
        )
    return (
        "<h2>Messwerte je Abschnitt</h2><table><thead><tr><th>Abschnitt</th><th>Ziel</th>"
        '<th class="num">Pakete</th><th class="num">Verlust</th><th class="num">Latenz ø</th>'
        '<th class="num">max</th><th class="num">Jitter</th><th class="num">ø unter Last</th><th>Weiteres</th>'
        f"<th>Befund</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
        '<p class="sub">Alle Ziele wurden gleichzeitig gemessen. Ein Router, der selbst schlechter antwortet als '
        "die Ziele dahinter, ist nicht die Ursache: Pings an ihn selbst bearbeitet er nachrangig.</p>"
    )


def _points(p: dict, buckets: int = 240) -> list[list]:
    """Ping-Reihe in Diagrammpunkte ``[t, ø, min, max]``; Lücken bleiben Lücken."""
    series = p.get("series") or []
    step = max(1, -(-len(series) // buckets))
    out = []
    for i in range(0, len(series), step):
        vals = [x for x in series[i : i + step] if x is not None]
        t = p["start"] + (i + step / 2) * p["period_s"]
        out.append([t, sum(vals) / len(vals), min(vals), max(vals)] if vals else [t, None, None, None])
    return out


def _charts(data: dict) -> str:
    out = []
    for key, title in (("idle", "Latenz ohne Last"), ("load", "Latenz während des Speedtests")):
        ts = [t for t in data["targets"] if (t.get(key) or {}).get("recv")][:8]
        if not ts:
            continue
        # Farbe hängt am Ziel, damit beide Diagramme vergleichbar sind.
        series = [{"label": t["name"], "color": color(t["id"]), "points": _points(t[key])} for t in ts]
        start = ts[0][key]["start"]
        end = start + max(len(t[key]["series"]) * t[key]["period_s"] for t in ts)
        legend = " &nbsp; ".join(
            f'<span class="sw" style="background:{color(t["id"])}"></span>{_e(t["name"])}' for t in ts
        )
        chart = line_chart(series, t0=start, t1=end, unit="ms", height=220, cid=f"fault-{key}", fit=True)
        out.append(f'<figure><div class="cap">{title}</div>{chart}<div class="sub">{legend}</div></figure>')
    return "<h2>Zeitlicher Verlauf der Messung</h2>" + "".join(out) if out else ""


def _environment(data: dict) -> str:
    own, l2, sp, path = data["own"], data.get("l2") or {}, data.get("speed"), data.get("path") or {}
    exp = data.get("expected") or {}
    nb = l2.get("neighbor")
    link = ", ".join(
        x
        for x in (
            f"{own['speed_mbps']} Mbit/s" if own.get("speed_mbps") else "",
            {"full": "Vollduplex", "half": "Halbduplex"}.get(own.get("duplex") or "", ""),
            f"{own['errors_delta']} Fehler während der Messung"
            if own.get("errors_delta") is not None
            else "",
        )
        if x
    )

    def rate(key: str) -> str:
        assert sp is not None
        want = f" (vereinbart {fmt('mbps', exp[key])})" if exp.get(key) else ""
        return _e(fmt("mbps", sp.get(key)) + want)

    rows: list[tuple[str, str | None]] = [
        ("Messanschluss", _e(f"{own.get('iface')} {', '.join(own.get('addresses') or [])}")),
        ("Verbindung", _e(link)),
        ("Angeschlossen an", _e(f"{nb['name']} Port {nb['port']}") if nb else None),
        ("Router", _e(own.get("gateway") or "nicht gefunden")),
        ("Provider-Knoten", _e(path.get("provider") or "nicht ermittelbar")),
    ]
    if l2.get("broadcast_pps") is not None:
        rows.append(("Broadcasts", _e(f"{fmt('num', round(l2['broadcast_pps'], 1))} pro Sekunde")))
        rows.append(("Topologieänderungen (STP)", _e(l2.get("stp_changes") or 0)))
    if sp:
        rows += [
            ("Download", rate("down")),
            ("Upload", rate("up")),
            ("Speedtest-Server", _e(sp.get("server") or "–")),
        ]
    rows += [
        (
            f"DNS {_e(s['server'])}",
            _e(f"{s['n'] - s['failed']} von {s['n']} Anfragen beantwortet, ø {fmt('ms', s['avg_ms'])}"),
        )
        for s in data.get("dns") or []
    ]
    return "<h2>Umgebung und weitere Messungen</h2>" + _kv(rows)


def _probes(data: dict) -> str:
    """Dieselbe Messung von den anderen Messpunkten aus."""
    out = []
    for p in data.get("probes") or []:
        head = f"<h3>{_e(p['name'])}{' · ' + _e(p['location']) if p.get('location') else ''}</h3>"
        if p.get("error"):
            out.append(f'{head}<p class="sub">Nicht ausgewertet: {_e(p["error"])}</p>')
            continue
        own, nb, sp, tp = (
            p["own"],
            (p.get("l2") or {}).get("neighbor"),
            p.get("speed"),
            p.get("throughput") or {},
        )
        link = ", ".join(
            x
            for x in (
                f"{own['speed_mbps']} Mbit/s" if own.get("speed_mbps") else "",
                {"full": "Vollduplex", "half": "Halbduplex"}.get(own.get("duplex") or "", ""),
                f"{own['errors_delta']} Fehler" if own.get("errors_delta") is not None else "",
            )
            if x
        )
        info: list[tuple[str, str | None]] = [
            ("Standort", "gleiches Netz" if p["kind"] == "lan" else "anderer Standort / VPN"),
            (
                "Anschluss",
                _e(f"{', '.join(own['addresses'])} – {link}" if link else ", ".join(own["addresses"])),
            ),
            ("Angeschlossen an", _e(f"{nb['name']} Port {nb['port']}") if nb else None),
        ]
        if tp.get("to_master") is not None:
            back = fmt("mbps", tp.get("from_master"))
            info.append(
                ("Durchsatz", _e(f"{fmt('mbps', tp['to_master'])} zum Messgerät, {back} vom Messgerät (TCP)"))
            )
        if sp:
            info.append(
                ("Internet dort", _e(f"Download {fmt('mbps', sp['down'])}, Upload {fmt('mbps', sp['up'])}"))
            )
        rows = "".join(
            f'<tr><td><b>{_e(t["name"])}</b><br><span class="sub">{_e(ROLES[t["role"]])} · {_e(t["host"])}</span></td>'
            f'<td class="num">{de(t["idle"]["sent"])}</td><td class="num">{fmt("pct", t["idle"]["loss_pct"])}</td>'
            f'<td class="num">{fmt("ms", t["idle"]["avg"])}</td><td class="num">{fmt("ms", t["idle"]["max"])}</td>'
            f'<td class="num">{fmt("ms", t["idle"]["jitter"])}</td></tr>'
            for t in p["targets"]
        )
        out.append(
            f'{head}{_kv(info)}<table><thead><tr><th>Ziel</th><th class="num">Pakete</th><th class="num">Verlust</th>'
            '<th class="num">Latenz ø</th><th class="num">max</th><th class="num">Jitter</th></tr></thead>'
            f"<tbody>{rows}</tbody></table>"
        )
    return "<h2>Weitere Messpunkte (Probes)</h2>" + "".join(out) if out else ""


def _switches(data: dict) -> str:
    out = []
    for sw in data.get("switches") or []:
        if sw.get("error"):
            continue
        # Aktive Ports und alle mit Fehlern; auffällige zuerst.
        ports = [p for p in sw["ports"] if p["up"] or p["errors_delta"]]
        ports.sort(key=lambda p: (-p["errors_delta"], p["duplex"] != "half", -p["discards_delta"]))
        rows = "".join(
            f'<tr class="{"fail" if p["errors_delta"] or p["duplex"] == "half" else ""}">'
            f"<td>{_e(p['name'])}</td><td>{_e(p['alias'])}</td>"
            f'<td class="num">{de(p["speed_mbps"]) + " Mbit/s" if p["speed_mbps"] else "–"}</td>'
            f"<td>{_e({'half': 'halb', 'full': 'voll'}.get(p['duplex'] or '', '–'))}</td>"
            f'<td class="num">{de(p["errors_delta"])}</td><td class="num">{de(p["errors_total"])}</td>'
            f'<td class="num">{de(p["discards_delta"])}</td></tr>'
            for p in ports[:60]
        )
        out.append(
            f"<h3>{_e(sw['name'])} ({_e(sw['host'])})</h3><table><thead><tr><th>Port</th><th>Beschreibung</th>"
            '<th class="num">Speed</th><th>Duplex</th><th class="num">neue Fehler</th>'
            '<th class="num">Fehler gesamt</th><th class="num">neu verworfen</th></tr></thead>'
            f"<tbody>{rows}</tbody></table>"
        )
    return "<h2>Switchports (SNMP)</h2>" + "".join(out) if out else ""


def _route(data: dict) -> str:
    path = data.get("path") or {}
    if not path.get("hops"):
        return ""
    rows = "".join(
        f'<tr class="{"warn" if h["verdict"] in ("loss", "latency") else ""}"><td class="num">{_e(h["hop"])}</td>'
        f'<td class="mono">{_e(h["ip"])}</td><td>{_e(h.get("host") or "")}</td><td>{_e(h.get("net") or "")}</td>'
        f'<td class="num">{fmt("ms", h.get("rtt_avg"))}</td><td class="num">{fmt("pct", h.get("loss_pct"))}</td>'
        f"<td>{_e(h['verdict_label'])}</td></tr>"
        for h in path["hops"]
    )
    return (
        f'<h2>Netzwerkpfad zu {_e(path["target"])}</h2><table><thead><tr><th class="num">Hop</th><th>Adresse</th>'
        '<th>Name</th><th>Netz (AS)</th><th class="num">ø</th><th class="num">Verlust</th><th>Bewertung</th>'
        f"</tr></thead><tbody>{rows}</tbody></table>"
    )


def _history(data: dict) -> str:
    h = data.get("history") or {}
    if not h.get("items"):
        return ""
    rows = []
    for i in h["items"]:
        cls, label = _SEVERITY[i["severity"]]
        out = f"{de(i['outages'])} ({fmt_duration(i['outage_s'])})" if i["outages"] else "–"
        rows.append(
            f'<tr class="{_cls(cls)}"><td>{_e(SEGMENTS[i["segment"]])}</td><td>{_e(i["type_label"])}: <b>{_e(i["name"])}</b>'
            f'<br><span class="sub">{_e(i["detail"])}</span></td><td class="num">{de(i["count"])}</td>'
            f'<td>{_e(i["text"])}</td><td class="num">{_e(out)}</td>'
            f'<td style="white-space:nowrap"><span class="dot"></span>{_e(label)}</td></tr>'
        )
    more = (
        f'<p class="sub">{de(h["skipped"])} weitere Quellen nicht ausgewertet.</p>'
        if h.get("skipped")
        else ""
    )
    return (
        f'<h2>Gespeicherte Tests <span class="sub">({local(h["since"])} – {local(h["until"])})</span></h2>'
        '<table><thead><tr><th>Abschnitt</th><th>Test</th><th class="num">Messwerte</th><th>Kernwerte</th>'
        f'<th class="num">Ausfälle</th><th>Bewertung</th></tr></thead><tbody>{"".join(rows)}</tbody></table>{more}'
    )


def render(snapshot: dict, *, sha256: str | None, draft: bool) -> str:
    meta, prof, data, verdict = snapshot["meta"], snapshot["profile"], snapshot["data"], snapshot["analysis"]
    tester = meta["tester"] or prof.get("tester") or ""
    org = " · ".join(x for x in (f"netprobe {snapshot['netprobe_version']}", prof.get("company")) if x)
    address = f"<br>{_e(prof['company_address'])}" if prof.get("company_address") else ""
    ref = _e(snapshot["report_no"]) + (f" · {_e(meta['customer'])}" if meta["customer"] else "")
    suspects = [s for s in verdict["suspects"] if s["level"] != "info"]
    parts = [
        f'<div class="docref">{ref}</div>',
        '<div class="draft">ENTWURF</div>' if draft else "",
        f'<table class="head"><tr><td style="width:42px">{_mark()}</td><td><h1>{_e(meta["title"])}</h1>'
        f'<div class="org">{_e(org)}{address}</div></td>'
        f'<td class="id">Bericht-Nr.<b>{_e(snapshot["report_no"])}</b>erstellt {local(_ts(snapshot["generated"]))}'
        "</td></tr></table>",
        f'<div class="banner {_cls(verdict["level"])}">{_e(verdict["headline"])}<span>Messung vom '
        f"{local(data['started'], True)} bis {local(data['finished'], True)}</span></div>",
        _chain(verdict),
    ]
    order: list[tuple[str, str | None]] = [
        ("Kunde", _e(meta["customer"])),
        ("Standort", _e(meta["location"])),
        ("Auftrag / Referenz", _e(meta["reference"])),
        ("Prüfer", _e(tester)),
    ]
    if any(v for _, v in order):
        parts += ["<h2>Auftrag</h2>", _kv(order)]
    if meta["conclusion"]:
        parts.append(
            f'<h2>Ergebnis und Empfehlung des Prüfers</h2><div class="text">{_ml(meta["conclusion"])}</div>'
        )
    if suspects:
        parts.append("<h2>Verdacht</h2>" + "".join(_suspect(i, s) for i, s in enumerate(suspects[:5], 1)))
        parts.append(
            '<p class="sub">Die Einstufung fasst alle Belege nach festen Regeln zusammen. Sie ist eine fachliche '
            "Eingrenzung, keine gemessene Wahrscheinlichkeit.</p>"
        )
    if verdict["cleared"]:
        parts.append("<h2>Geprüft und unauffällig</h2>" + _list(verdict["cleared"], "ok"))
    if verdict["notes"]:
        parts.append("<h2>Hinweise</h2>" + _list(verdict["notes"], "info"))
    parts += [
        _targets(data, verdict),
        _charts(data),
        _environment(data),
        _probes(data),
        _switches(data),
        _route(data),
        _history(data),
    ]
    if verdict["gaps"]:
        parts.append(
            '<h2>Grenzen dieser Messung</h2><ul class="f">'
            + "".join(f"<li>{_e(g)}</li>" for g in verdict["gaps"])
            + "</ul>"
        )
    foot = (
        "Der Bericht gibt die von netprobe zum genannten Zeitpunkt gemessenen Werte wieder. Sporadische Fehler, die "
        "während der Messung nicht auftraten, sind nur in den gespeicherten Tests erkennbar."
    )
    if prof.get("footer_note"):
        foot += f"<br>{_e(prof['footer_note'])}"
    if sha256:
        foot += (
            f'<br><br>Prüfsumme (SHA-256) der Messdaten dieses Berichts:<br><span class="hash">{_e(sha256)}</span>'
            "<br>Die Prüfsumme kann in netprobe unter „Berichte → Kontrolle“ nachgerechnet werden."
        )
    parts.append(
        f'<div class="foot">{foot}<table class="sign"><tr><td>Ort, Datum</td>'
        f"<td>Unterschrift{' (' + _e(tester) + ')' if tester else ''}</td></tr></table></div>"
    )
    return (
        '<!doctype html><html lang="de"><head><meta charset="utf-8">'
        f"<title>{_e(meta['title'])} {_e(snapshot['report_no'])}</title><style>{STYLE}{_EXTRA_STYLE}</style></head>"
        f"<body>{''.join(parts)}</body></html>"
    )

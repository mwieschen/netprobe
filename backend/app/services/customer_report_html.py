"""Kundenbericht als druckfertiges HTML (Grundlage für Vorschau, Browser-Druck und PDF).

Rein: rendert ausschließlich aus dem Snapshot (``customer_report.build_snapshot``),
liest weder DB noch Einstellungen. Alle dynamischen Werte werden HTML-escaped. Layout
bewusst mit Tabellen statt Grid/Flex, damit WeasyPrint und Browser identisch drucken.
"""

from __future__ import annotations

import html

from app.services.report_charts import line_chart, safe_color
from app.services.report_spec import (
    PROFILE_PARAM_KEYS,
    SEVERITY_LABEL,
    SEVERITY_ORDER,
    TYPES,
    de,
    fmt,
    fmt_duration,
    local,
    profile_text,
    threshold_for,
)

_CLASS_OK = frozenset({"", "ok", "info", "warn", "fail", "crit", "critical", "err", "nodata"})


def _cls(v: object) -> str:
    """CSS-Klassen nur aus fester Liste übernehmen."""
    return v if isinstance(v, str) and v in _CLASS_OK else ""

def _e(v: object) -> str:
    return html.escape("" if v is None else str(v))


def _ml(v: str) -> str:
    """Mehrzeiliger Freitext: escapen, Absätze erhalten."""
    paras = [p.strip() for p in (v or "").replace("\r\n", "\n").split("\n\n") if p.strip()]
    return "".join(f"<p>{_e(p).replace(chr(10), '<br>')}</p>" for p in paras)


_LEVEL_CLASS = {"critical": "fail", "warning": "warn", "info": "info", "ok": "ok"}

STYLE = """
@page { size: A4; margin: 16mm 13mm 18mm;
  @bottom-left { content: string(docref); font: 8px 'Segoe UI', Arial, 'Liberation Sans', 'DejaVu Sans', sans-serif; color: #5e6e7f; }
  @bottom-right { content: "Seite " counter(page) " von " counter(pages);
    font: 8px 'Segoe UI', Arial, 'Liberation Sans', 'DejaVu Sans', sans-serif; color: #5e6e7f; } }
* { box-sizing: border-box; }
html { background: #e9edf1; }
body { font-family: 'Segoe UI', Arial, 'Liberation Sans', 'DejaVu Sans', sans-serif; color: #1b2733; font-size: 10.5px; line-height: 1.45;
  max-width: 210mm; margin: 0 auto; padding: 14mm 13mm; background: #fff; }
@media print { html { background: #fff; } body { padding: 0; max-width: none; } }
.docref { string-set: docref content(); display: none; }
.head { width: 100%; border-collapse: collapse; border-bottom: 2px solid #1b2733; margin-bottom: 12px; }
.head td { border: 0; padding: 0 0 10px; vertical-align: middle; }
.mark { width: 30px; height: 30px; border-radius: 6px; background: #1f2d3d; padding: 5px; }
.mark table { border-collapse: separate; border-spacing: 2.5px; width: 100%; height: 100%; }
.mark td { padding: 0; border: 0; background: #2e9a58; border-radius: 1px; }
.mark td.g { background: #a9b4bf; } .mark td.b { background: #3b82c4; }
.head h1 { font-size: 20px; margin: 0; font-weight: 600; letter-spacing: -.01em; }
.head .org { color: #5e6e7f; }
.head .id { text-align: right; color: #5e6e7f; white-space: nowrap; }
.head .id b { display: block; color: #1b2733; font-family: Consolas, 'Liberation Mono', 'DejaVu Sans Mono', monospace; font-size: 13px; }
.banner { padding: 10px 14px; border-radius: 6px; font-size: 15px; font-weight: 700; margin-bottom: 14px;
  border-left: 5px solid; }
.banner.ok { background: #e1f2e7; border-color: #2e9a58; color: #1d6b3c; }
.banner.warn { background: #fbf1db; border-color: #c98e12; color: #8a600a; }
.banner.fail { background: #f9e4e1; border-color: #c23b2c; color: #9a2a1e; }
.banner span { display: block; font-size: 10.5px; font-weight: 400; color: #1b2733; margin-top: 2px; }
h2 { font-size: 13.5px; margin: 20px 0 7px; font-weight: 600; border-bottom: 1px solid #c9d2db;
  padding-bottom: 3px; page-break-after: avoid; }
h2 .sub { font-weight: 400; }
h3 { font-size: 11px; margin: 12px 0 4px; font-weight: 600; color: #34465a; page-break-after: avoid; }
h2.part { font-size: 16px; border-bottom: 2px solid #1b2733; margin-top: 26px; }
.cols { width: 100%; border-collapse: collapse; }
.cols > tbody > tr > td { width: 50%; vertical-align: top; border: 0; padding: 0 9px 0 0; }
.cols > tbody > tr > td + td { padding: 0 0 0 9px; }
table { border-collapse: collapse; width: 100%; }
th, td { padding: 3px 6px; text-align: left; vertical-align: top; border-bottom: 1px solid #dde3e9; }
thead th { background: #edf0f3; font-weight: 600; font-size: 9.5px; }
thead { display: table-header-group; }
tr { page-break-inside: avoid; }
table.kv th { width: 40%; color: #5e6e7f; font-weight: 400; border: 0; padding: 2px 6px 2px 0; }
table.kv td { border: 0; padding: 2px 0; }
.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.mono, code { font-family: Consolas, 'Liberation Mono', 'DejaVu Sans Mono', monospace; font-size: 9.5px; }
.sub, .muted { color: #5e6e7f; font-size: 9.5px; }
.dot { display: inline-block; width: 7px; height: 7px; border-radius: 50%; margin-right: 5px; background: #a9b4bf;
  vertical-align: 1px; }
.ok .dot, .dot.ok { background: #2e9a58; } .warn .dot, .dot.warn { background: #c98e12; }
.fail .dot, .dot.fail { background: #c23b2c; } .info .dot, .dot.info { background: #2361a6; }
tr.fail td { background: #fdf3f1; } tr.warn td { background: #fffaf0; }
.sw { display: inline-block; width: 18px; height: 4px; border-radius: 2px; vertical-align: 2px; margin-right: 6px; }
ul.f { list-style: none; padding: 0; margin: 0; }
ul.f li { padding: 4px 8px; border-left: 3px solid #b9c3cd; margin-bottom: 4px; background: #f6f8fa;
  page-break-inside: avoid; }
ul.f li.fail { border-color: #c23b2c; } ul.f li.warn { border-color: #c98e12; }
ul.f li.ok { border-color: #2e9a58; } ul.f li.info { border-color: #2361a6; }
.tiles { width: 100%; border-collapse: separate; border-spacing: 6px; margin: 0 -6px 4px; }
.tiles td { border: 1px solid #dde3e9; border-radius: 5px; padding: 6px 8px; width: 25%; background: #fafbfc; }
.tiles .l { color: #5e6e7f; font-size: 9px; }
.tiles .v { font-size: 14px; font-weight: 600; font-variant-numeric: tabular-nums; white-space: nowrap; }
.tiles td.empty { border: 0; background: none; }
figure { margin: 4px 0 10px; page-break-inside: avoid; }
figure .cap { font-size: 10px; font-weight: 600; color: #34465a; margin-bottom: 2px; }
svg.chart { width: 100%; height: auto; display: block; }
.legend td { border-bottom: 1px solid #eef1f4; }
.note { border: 1px solid #c9d2db; border-left: 3px solid #2361a6; background: #f5f8fc; padding: 6px 9px;
  margin: 6px 0; page-break-inside: avoid; }
.note p, .text p { margin: 0 0 5px; } .note p:last-child, .text p:last-child { margin-bottom: 0; }
.note .t { font-weight: 600; font-size: 9.5px; color: #2361a6; margin-bottom: 2px; }
.block { page-break-inside: auto; }
.block-head { page-break-after: avoid; }
.foot { margin-top: 18px; padding-top: 8px; border-top: 1px solid #c9d2db; color: #5e6e7f; font-size: 9px;
  page-break-inside: avoid; }
.sign { width: 100%; border-collapse: separate; border-spacing: 40px 0; margin: 34px -40px 0; }
.sign td { border: 0; border-top: 1px solid #1b2733; padding-top: 3px; color: #5e6e7f; width: 50%; }
.draft { position: fixed; top: 40%; left: 0; right: 0; text-align: center; font-size: 110px; font-weight: 800;
  color: rgba(194, 59, 44, .08); transform: rotate(-28deg); z-index: 0; pointer-events: none; }
.hash { font-family: Consolas, 'Liberation Mono', 'DejaVu Sans Mono', monospace; font-size: 9px; word-break: break-all; color: #1b2733; }
"""


def _mark() -> str:
    cls = ["", "g", "", "b", "", "", "", "g", ""]
    rows = "".join(
        "<tr>" + "".join(f'<td class="{cls[r * 3 + c]}"></td>' for c in range(3)) + "</tr>" for r in range(3)
    )
    return f'<div class="mark"><table>{rows}</table></div>'


def _kv(rows: list[tuple[str, str | None]]) -> str:
    body = "".join(f"<tr><th>{_e(k)}</th><td>{v}</td></tr>" for k, v in rows if v)
    return f'<table class="kv">{body}</table>'


def _worst(findings: list[dict]) -> str:
    if not findings:
        return ""
    return max((f["severity"] for f in findings), key=lambda s: SEVERITY_ORDER[s])


def _headline(src: dict) -> str:
    """Kernwert einer Quelle für die Übersicht."""
    s = src["stats"]
    t = src["type"]
    if not s.get("count"):
        return '<span class="muted">keine Messwerte</span>'
    if t in ("ping", "wachtl"):
        return f"Verlust {fmt('pct', s.get('loss_pct'))} · ø {fmt('ms', s.get('rtt.avg'))}"
    if t in ("wan", "voip"):
        key = "rtt.avg" if t == "wan" else "sip.avg"
        return f"Verfügbar {fmt('pct', s.get('availability'))} · ø {fmt('ms', s.get(key))}"
    if t == "health":
        return f"Verfügbar {fmt('pct', s.get('availability'))} · ø {fmt('ms', s.get('resp.avg'))}"
    if t == "speedtest":
        return f"↓ {fmt('mbps', s.get('down.avg'))} · ↑ {fmt('mbps', s.get('up.avg'))}"
    if t == "iperf":
        return f"ø {fmt('mbps', s.get('recv.avg') or s.get('sent.avg'))}"
    if t == "traceroute":
        return f"Ziel erreicht {fmt('pct', s.get('availability'))} · ø {fmt('ms', s.get('lat.avg'))}"
    if t == "mtu":
        return fmt("byte", s.get("mtu.last"))
    if t == "retransmission":
        return f"ø {fmt('pct', s.get('rate.avg'))} · max {fmt('pct', s.get('rate.max'))}"
    return ""


def _src_title(src: dict) -> str:
    return f"{src['type_label']}: {src['name']}"


def _chart(
    snapshot: dict,
    cid: str,
    series: list[dict],
    unit: str,
    *,
    type_key: str | None = None,
    metric: str | None = None,
    params: dict | None = None,
    band: bool = False,
    area: bool = False,
    height: int = 230,
    src_th: dict | None = None,
) -> str:
    th, label = (None, "")
    if type_key and metric:
        th, label = threshold_for(type_key, metric, src_th or snapshot["thresholds"], params or {})
    p = snapshot["period"]
    return line_chart(
        series,
        t0=p["start"],
        t1=p["end"],
        unit=unit,
        threshold=th,
        threshold_label=label,
        band=band,
        area=area,
        height=height,
        cid=cid,
        threshold_min=type_key == "speedtest",
    )


def _metric_stats_cells(src: dict, metric: str) -> str:
    spec = TYPES[src["type"]]
    m = spec.metric(metric)
    s = src["stats"]
    kind = m.kind if m else "num"
    return "".join(
        f'<td class="num">{fmt(kind, s.get(f"{metric}.{agg}"))}</td>' for agg in ("avg", "min", "max", "p95")
    )


# --------------------------------------------------------------------------- #
# Abschnitte
# --------------------------------------------------------------------------- #


def _overview(snapshot: dict) -> str:
    rows = []
    keys = [b["key"] for b in snapshot["blocks"]]
    for ov in snapshot["overlays"]:
        for s in ov["series"]:
            if s["key"] not in keys:
                keys.append(s["key"])
    for k in keys:
        src = snapshot["sources"][k]
        w = _worst(src.get("findings") or [])
        cls = _LEVEL_CLASS.get(w, "")
        label = SEVERITY_LABEL.get(w, "nicht bewertet")
        rows.append(
            f'<tr class="{_cls(cls)}"><td><span class="sw" style="background:{safe_color(src["color"])}"></span>'
            f'{_e(src["type_label"])}</td><td><b>{_e(src["name"])}</b><br><span class="sub">{_e(src["detail"])}'
            f'</span></td><td class="num">{de(int(src["stats"].get("count") or 0))}</td>'
            f'<td>{_headline(src)}</td><td style="white-space:nowrap"><span class="dot"></span>{_e(label)}</td></tr>'
        )
    return (
        '<h2>Übersicht</h2><table><thead><tr><th>Test</th><th>Messobjekt</th><th class="num">Messwerte</th>'
        f"<th>Kernwerte</th><th>Bewertung</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def _findings(snapshot: dict) -> str:
    items = []
    for f in snapshot["findings"]:
        cls = _LEVEL_CLASS[f["severity"]]
        detail = f'<br><span class="sub">{_e(f["detail"])}</span>' if f.get("detail") else ""
        items.append(
            f'<li class="{_cls(cls)}"><b>{SEVERITY_LABEL[f["severity"]]}:</b> {_e(f["title"])}{detail}</li>'
        )
    body = "".join(items) or '<li class="ok">Keine Auffälligkeiten.</li>'
    return f'<h2>Bewertung</h2><ul class="f">{body}</ul>'


def _overlay(snapshot: dict, idx: int, ov: dict) -> str:
    srcs = snapshot["sources"]
    first = srcs[ov["series"][0]["key"]]
    m0 = TYPES[first["type"]].metric(ov["series"][0]["metric"])
    unit = m0.unit if m0 else ""
    metric_labels = sorted(
        {
            TYPES[srcs[s["key"]]["type"]].metric(s["metric"]).label  # type: ignore[union-attr]
            for s in ov["series"]
        }
    )
    title = ov["title"] or f"{' / '.join(metric_labels)} im Vergleich"
    series = [
        {
            "label": srcs[s["key"]]["name"],
            "color": srcs[s["key"]]["color"],
            "points": srcs[s["key"]]["series"][s["metric"]],
        }
        for s in ov["series"]
    ]
    parts = [f'<div class="block"><h2>{_e(title)} <span class="sub">({_e(unit)})</span></h2>']
    th, th_label = (None, "")
    types = {srcs[s["key"]]["type"] for s in ov["series"]}
    metrics = {s["metric"] for s in ov["series"]}
    profs = {srcs[s["key"]].get("profile", "") for s in ov["series"]}
    if len(types) == 1 and len(metrics) == 1 and len(profs) == 1:
        th, th_label = threshold_for(
            next(iter(types)),
            next(iter(metrics)),
            first.get("th") or snapshot["thresholds"],
            first.get("params") or {},
        )
    p = snapshot["period"]
    parts.append(
        "<figure>"
        + line_chart(
            series,
            t0=p["start"],
            t1=p["end"],
            unit=unit,
            threshold=th,
            threshold_label=th_label,
            height=270,
            cid=f"ov{idx}",
        )
        + "</figure>"
    )
    leg = []
    for s in ov["series"]:
        src = srcs[s["key"]]
        m = TYPES[src["type"]].metric(s["metric"])
        leg.append(
            f'<tr><td><span class="sw" style="background:{safe_color(src["color"])}"></span><b>{_e(src["name"])}</b>'
            f'<br><span class="sub">{_e(src["type_label"])} · {_e(src["detail"])}</span></td>'
            f"<td>{_e(m.label if m else s['metric'])}</td>{_metric_stats_cells(src, s['metric'])}</tr>"
        )
    parts.append(
        '<table class="legend"><thead><tr><th>Kurve</th><th>Messgröße</th><th class="num">ø</th>'
        '<th class="num">min</th><th class="num">max</th><th class="num">95 %-Perz.</th></tr></thead>'
        f"<tbody>{''.join(leg)}</tbody></table>"
    )
    if ov["individual"] and len(ov["series"]) > 1:
        parts.append("<h3>Einzeldarstellung</h3>")
        for j, s in enumerate(ov["series"]):
            src = srcs[s["key"]]
            m = TYPES[src["type"]].metric(s["metric"])
            cap = (
                f'<div class="cap"><span class="sw" style="background:{safe_color(src["color"])}"></span>'
                f"{_e(src['name'])} – {_e(m.label if m else s['metric'])}</div>"
            )
            chart = _chart(
                snapshot,
                f"ov{idx}s{j}",
                [{"label": src["name"], "color": src["color"], "points": src["series"][s["metric"]]}],
                unit,
                type_key=src["type"],
                metric=s["metric"],
                params=src.get("params"),
                band=bool(m and m.band),
                area=True,
                height=200,
                src_th=src.get("th"),
            )
            parts.append(f"<figure>{cap}{chart}</figure>")
    parts.append("</div>")
    return "".join(parts)


_PARAM_FIELDS = {"down_share", "up_share", "below_90"}


def _tiles(src: dict, fields: list[str]) -> str:
    spec = TYPES[src["type"]]
    defs = {f.key: f for f in spec.fields}
    cells = []
    for key in fields:
        f = defs.get(key)
        if f is None:
            continue
        v = src["stats"].get(key)
        if key == "hops":
            continue  # eigener Abschnitt
        if v is None and key in _PARAM_FIELDS:
            continue  # ohne vereinbarte Rate nicht aussagekräftig
        cells.append(f'<td><div class="l">{_e(f.label)}</div><div class="v">{_e(fmt(f.kind, v))}</div></td>')
    if not cells:
        return ""
    rows = []
    for i in range(0, len(cells), 4):
        chunk = cells[i : i + 4]
        chunk += ['<td class="empty"></td>'] * (4 - len(chunk))
        rows.append("<tr>" + "".join(chunk) + "</tr>")
    return f'<table class="tiles">{"".join(rows)}</table>'


def _outage_table(src: dict) -> str:
    outs = src.get("outages") or []
    if not outs:
        return '<h3>Ausfälle</h3><p class="sub">Keine Ausfälle im Berichtszeitraum festgestellt.</p>'
    rows = "".join(
        f'<tr class="fail"><td>{local(o["from"], True)}</td>'
        f"<td>{local(o['until'], True) if o['until'] else 'bis Ende des Zeitraums'}</td>"
        f'<td class="num">{fmt_duration(o["duration_s"])}</td><td class="num">{de(int(o["n"]))}</td>'
        f"<td>{_e(o.get('note') or '')}</td></tr>"
        for o in outs
    )
    more = ""
    if src.get("outages_total", 0) > len(outs):
        more = f'<p class="sub">… und {de(src["outages_total"] - len(outs))} weitere.</p>'
    unit = "Minuten" if src["type"] in ("ping", "wachtl") else "Messungen"
    return (
        f"<h3>Ausfälle ({de(int(src.get('outages_total', len(outs))))})</h3>"
        '<table><thead><tr><th>Beginn</th><th>Ende (wieder erreichbar)</th><th class="num">Dauer</th>'
        f'<th class="num">{unit}</th><th>Hinweis</th></tr></thead><tbody>{rows}</tbody></table>{more}'
    )


def _data_table(tbl: dict) -> str:
    nf = tbl["num_from"]
    head = "".join(
        f'<th class="{"num" if i >= nf and i < len(tbl["columns"]) - (1 if tbl["mode"] == "single" else 0) else ""}">'
        f"{_e(c)}</th>"
        for i, c in enumerate(tbl["columns"])
    )
    last_text = tbl["mode"] == "single"
    body = []
    for r in tbl["rows"]:
        cells = []
        for i, c in enumerate(r["cells"]):
            num = i >= nf and not (last_text and i == len(r["cells"]) - 1)
            if i == 1 and tbl["mode"] == "single":
                cells.append(f'<td><span class="dot"></span>{_e(c)}</td>')
            else:
                cells.append(f'<td class="{"num" if num else ""}">{_e(c)}</td>')
        body.append(f'<tr class="{_cls(r["level"])}">{"".join(cells)}</tr>')
    if not body:
        body.append(f'<tr><td colspan="{len(tbl["columns"])}" class="muted">Keine Messwerte.</td></tr>')
    if tbl["mode"] == "single":
        cap = "Einzelmessungen"
    else:
        p = tbl["period_s"]
        cap = "Verlauf je " + {
            3600: "Stunde",
            10800: "3 Stunden",
            21600: "6 Stunden",
            86400: "Tag",
            604800: "Woche",
        }.get(p, "Monat")
    return f"<h3>{cap}</h3><table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def _hops_table(src: dict) -> str:
    hops = (src.get("extra") or {}).get("hops") or []
    if not hops:
        return ""
    rows = "".join(
        f'<tr><td class="num">{h["n"]}</td><td class="mono">{_e(h["ip"])}</td><td>{_e(h["host"])}</td>'
        f'<td>{_e(h["where"])}</td><td>{_e(h["asn"])}</td><td class="num">{fmt("ms", h["avg"])}</td>'
        f'<td class="num">{fmt("pct", h["loss"])}</td></tr>'
        for h in hops
    )
    when = local((src.get("extra") or {}).get("hops_ts"))
    return (
        f'<h3>Netzwerkpfad (letzter Durchlauf, {when})</h3><table><thead><tr><th class="num">Hop</th>'
        '<th>Adresse</th><th>Name</th><th>Standort</th><th>Netz (AS)</th><th class="num">ø</th>'
        f'<th class="num">Verlust</th></tr></thead><tbody>{rows}</tbody></table>'
    )


def _block(snapshot: dict, idx: int, b: dict) -> str:
    src = snapshot["sources"][b["key"]]
    spec = TYPES[src["type"]]
    s = src["stats"]
    span = ""
    if s.get("first") is not None:
        span = f"Messwerte {local(s['first'])} – {local(s['last'])}"
    parts = [
        '<div class="block"><div class="block-head">'
        f'<h2><span class="sw" style="background:{safe_color(src["color"])}"></span>{_e(_src_title(src))}</h2>'
        f'<div class="sub" style="margin:-3px 0 6px">{_e(src["detail"])}{" · " + span if span else ""}</div></div>'
    ]
    params = {k: v for k, v in (src.get("params") or {}).items() if k not in PROFILE_PARAM_KEYS}
    if src.get("profile") and src.get("th"):
        parts.append(
            f'<div class="sub" style="margin-bottom:4px">Bewertungsprofil {_e(profile_text(src["profile"], src["th"]))}</div>'
        )
    if params:
        pdefs = {p.key: p for p in spec.params}
        parts.append(
            '<div class="sub" style="margin-bottom:4px">'
            + " · ".join(
                f"{_e((pdefs[k].label if k in pdefs else k).split(' (')[0])}: {_e(fmt(pdefs[k].kind if k in pdefs else 'num', v))}"
                for k, v in params.items()
            )
            + "</div>"
        )
    parts.append(_tiles(src, b["fields"]))
    if not s.get("count"):
        parts.append('<p class="muted">Im Berichtszeitraum liegen für diesen Test keine Messwerte vor.</p>')
    for j, metric in enumerate(b["charts"]):
        m = spec.metric(metric)
        if m is None:
            continue
        chart = _chart(
            snapshot,
            f"b{idx}m{j}",
            [{"label": src["name"], "color": src["color"], "points": src["series"].get(metric, [])}],
            m.unit,
            type_key=src["type"],
            metric=metric,
            params=params,
            band=m.band,
            area=True,
            height=220,
            src_th=src.get("th"),
        )
        parts.append(
            f'<figure><div class="cap">{_e(m.label)} <span class="sub">({_e(m.unit)})</span></div>'
            f"{chart}</figure>"
        )
    if b["outages"]:
        parts.append(_outage_table(src))
    if b["hops"] and "hops" in b["fields"]:
        parts.append(_hops_table(src))
    if b["table"] and src.get("table"):
        parts.append(_data_table(src["table"]))
    if b["comment"]:
        parts.append(f'<div class="note"><div class="t">Anmerkung des Prüfers</div>{_ml(b["comment"])}</div>')
    parts.append("</div>")
    return "".join(parts)


_METHOD = {
    "ping": "ICMP-Echo im Sekundentakt; Kennzahlen aus Rohwerten bzw. 5-Minuten-Verdichtung, "
    "Ausfälle auf Minutenbasis (alle Pakete einer Minute verloren).",
    "wan": "Periodische ICMP-Messreihen (mehrere Pakete je Messung) mit Latenz, Jitter und Verlust.",
    "speedtest": "Ookla-Speedtest-CLI gegen den gewählten bzw. nächstgelegenen Server.",
    "iperf": "iperf3-Durchsatzmessung (TCP/UDP) gegen den genannten iperf3-Server.",
    "voip": "SIP-OPTIONS (UDP/TCP), TLS-Handshake, WebRTC-Ports und ICMP-Qualität zum Telefonsystem; "
    "es werden keine Gespräche aufgebaut.",
    "health": "Protokollprüfung des Dienstes (DNS, HTTP, SMTP/IMAP, NTP) ohne Anmeldung.",
    "wachtl": "Messungen der Wachtl-Clients am Arbeitsplatz, minütlich verdichtet; "
    "Ausfälle = Minuten ohne eine einzige Antwort.",
    "traceroute": "mtr bzw. traceroute; Pfadwechsel = abweichende Hop-Folge zwischen zwei Durchläufen.",
    "mtu": "Binäre Suche mit ICMP-Paketen und gesetztem Don't-Fragment-Bit.",
    "retransmission": "Mitschnitt mit dumpcap, Auswertung von tcp.analysis.retransmission mit tshark.",
}


def _method(snapshot: dict) -> str:
    types = []
    for src in snapshot["sources"].values():
        if src["type"] not in types:
            types.append(src["type"])
    rows = "".join(f"<tr><th>{_e(TYPES[t].label)}</th><td>{_e(_METHOD[t])}</td></tr>" for t in types)
    th = snapshot["thresholds"]
    limits = (
        f"Paketverlust &gt; {fmt('pct', th['loss_warn_pct'])} (kritisch ab "
        f"{fmt('pct', max(5.0, th['loss_warn_pct'] * 5))}), Latenz ø &gt; {fmt('ms', th['latency_warn_ms'])}, "
        f"Jitter ø &gt; {fmt('ms', th['jitter_warn_ms'])}, Verfügbarkeit &lt; 100 % (kritisch unter 95 %), "
        f"Pfad-MTU &lt; {de(int(th['mtu_info_below']))} Byte, Retransmission-Rate ab "
        f"{fmt('pct', th['retrans_warn_pct'])} (Alarm ab {fmt('pct', th['retrans_alert_pct'])})."
    )
    used: dict[str, str] = {}
    for src in snapshot["sources"].values():
        if src.get("profile") and src.get("th"):
            used.setdefault(profile_text(src["profile"], src["th"]), "")
    if used:
        limits += " Für Latenz, Jitter und Verlust gilt je Test das angegebene Bewertungsprofil: " + "; ".join(
            _e(t) for t in used
        ) + "."
    data_rows = "".join(
        f'<tr><td><span class="sw" style="background:{safe_color(s["color"])}"></span>{_e(_src_title(s))}</td>'
        f"<td>{local(s['stats'].get('first'))}</td><td>{local(s['stats'].get('last'))}</td>"
        f'<td class="num">{de(int(s["stats"].get("count") or 0))}</td></tr>'
        for s in snapshot["sources"].values()
    )
    return (
        "<h2>Messverfahren und Datenbasis</h2>"
        f'<table class="kv">{rows}<tr><th>Bewertungsschwellen</th><td>{limits}</td></tr></table>'
        "<h3>Datenbasis</h3><table><thead><tr><th>Quelle</th><th>Erster Messwert</th><th>Letzter Messwert</th>"
        f'<th class="num">Messwerte</th></tr></thead><tbody>{data_rows}</tbody></table>'
        '<p class="sub">Diagramme zeigen bei vielen Messwerten Mittelwerte je Zeitabschnitt; der hellere Bereich '
        "um die Linie markiert Minimum und Maximum des Abschnitts. Lücken in einer Linie bedeuten, dass in diesem "
        "Zeitraum keine Messwerte vorliegen.</p>"
    )


def render(snapshot: dict, *, sha256: str | None, draft: bool) -> str:
    meta = snapshot["meta"]
    prof = snapshot.get("profile") or {}
    opts = snapshot["options"]
    p = snapshot["period"]
    tester = meta.get("tester") or prof.get("tester") or ""
    verdict = snapshot["verdict"]
    n_src = len(snapshot["sources"])

    org = " · ".join(x for x in (f"netprobe {snapshot['netprobe_version']}", prof.get("company")) if x)
    parts: list[str] = [
        f'<div class="docref">{_e(snapshot["report_no"])}{" · " + _e(meta["customer"]) if meta["customer"] else ""}'
        "</div>",
    ]
    if draft:
        parts.append('<div class="draft">ENTWURF</div>')
    parts.append(
        '<table class="head"><tr>'
        f'<td style="width:42px">{_mark()}</td>'
        f'<td><h1>{_e(meta["title"])}</h1><div class="org">{_e(org)}'
        f"{'<br>' + _e(prof['company_address']) if prof.get('company_address') else ''}</div></td>"
        f'<td class="id">Bericht-Nr.<b>{_e(snapshot["report_no"])}</b>'
        f"erstellt {local(_ts(snapshot['generated']))}</td></tr></table>"
    )
    parts.append(
        f'<div class="banner {_cls(verdict["level"])}">{_e(verdict["text"])}<span>Berichtszeitraum '
        f"{local(p['start'])} – {local(p['end'])} · {n_src} Messobjekt{'' if n_src == 1 else 'e'} ausgewertet"
        f"{' · ' + _e(meta['customer']) if meta['customer'] else ''}</span></div>"
    )

    scope = "".join(
        f'<tr><td style="border:0;padding:1px 0"><span class="sw" style="background:{safe_color(s["color"])}"></span>'
        f"{_e(s['type_label'])}: <b>{_e(s['name'])}</b></td></tr>"
        for s in snapshot["sources"].values()
    )
    parts.append(
        '<table class="cols"><tr><td><h2>Auftrag</h2>'
        + _kv(
            [
                ("Kunde", _e(meta["customer"])),
                ("Standort", _e(meta["location"])),
                ("Auftrag / Referenz", _e(meta["reference"])),
                ("Berichtszeitraum", f"{local(p['start'])} – {local(p['end'])}"),
                ("Dauer", fmt_duration(p["end"] - p["start"])),
                ("Prüfer", _e(tester)),
                ("Erstellt mit", f"netprobe {_e(snapshot['netprobe_version'])}"),
            ]
        )
        + f"</td><td><h2>Messumfang</h2><table>{scope}</table></td></tr></table>"
    )

    if meta["conclusion"]:
        parts.append(f'<h2>Ergebnis und Empfehlung</h2><div class="text">{_ml(meta["conclusion"])}</div>')
    if opts["summary"]:
        parts.append(_overview(snapshot))
    if opts["findings"]:
        parts.append(_findings(snapshot))

    if snapshot["overlays"]:
        parts.append('<h2 class="part">Vergleich</h2>')
        for i, ov in enumerate(snapshot["overlays"]):
            parts.append(_overlay(snapshot, i, ov))
    if snapshot["blocks"]:
        parts.append('<h2 class="part">Einzelauswertung</h2>')
        for i, b in enumerate(snapshot["blocks"]):
            parts.append(_block(snapshot, i, b))

    if meta["notes"]:
        parts.append(f'<h2>Anmerkungen</h2><div class="text">{_ml(meta["notes"])}</div>')
    if opts["method"]:
        parts.append(_method(snapshot))

    foot = [
        '<div class="foot">',
        "Der Bericht gibt die von netprobe im genannten Zeitraum aufgezeichneten Messwerte wieder. "
        "Zwischen zwei Messungen liegende, sehr kurze Unterbrechungen werden je nach Messintervall nicht erfasst. "
        "Die Messwerte belegen die Qualität auf Netzwerk- bzw. Transportebene, nicht die fachliche Funktion "
        "einzelner Anwendungen.",
    ]
    if prof.get("footer_note"):
        foot.append(f"<br>{_e(prof['footer_note'])}")
    if sha256:
        foot.append(
            f'<br><br>Prüfsumme (SHA-256) der Messdaten dieses Berichts:<br><span class="hash">{_e(sha256)}</span>'
            "<br>Die Prüfsumme kann in netprobe unter „Berichte → Kontrolle“ nachgerechnet werden; jede "
            "nachträgliche Änderung an den Messdaten führt zu einer anderen Prüfsumme."
        )
    else:
        foot.append("<br><br><b>Entwurf</b> – noch ohne Bericht-Nr. und Prüfsumme.")
    if opts["signature"]:
        foot.append(
            '<table class="sign"><tr><td>Ort, Datum</td>'
            f"<td>Unterschrift{' (' + _e(tester) + ')' if tester else ''}</td></tr></table>"
        )
    foot.append("</div>")
    parts.append("".join(foot))

    title = f"{meta['title']} {snapshot['report_no']}"
    return (
        '<!doctype html><html lang="de"><head><meta charset="utf-8">'
        f"<title>{_e(title)}</title><style>{STYLE}</style></head><body>{''.join(parts)}</body></html>"
    )


def _ts(iso: str) -> float:
    from datetime import datetime

    return datetime.fromisoformat(iso).timestamp()

"""Diagramme für den Kundenbericht als reines SVG (ohne JavaScript).

Der Bericht muss im Browser, im Druck und als PDF (WeasyPrint) identisch aussehen –
deshalb werden die Diagramme serverseitig als statisches SVG gezeichnet statt mit
ECharts. Alle Funktionen hier sind rein (keine DB, keine Einstellungen) und damit
ohne IO testbar.

Punktformat überall: ``[t, avg, min, max]`` mit ``t`` = Unix-Sekunden (UTC) und
``avg``/``min``/``max`` als ``float | None``.
"""

from __future__ import annotations

import html
import math
import re
from datetime import datetime
from statistics import median
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Berlin")

# Gut unterscheidbare, druckfeste Farben (auch in Graustufen noch trennbar).
PALETTE: tuple[str, ...] = (
    "#1f5fbf",  # Blau
    "#d1495b",  # Rot
    "#2a9d5c",  # Grün
    "#e08a1e",  # Orange
    "#7b4fc9",  # Violett
    "#1597a8",  # Petrol
    "#c2408f",  # Magenta
    "#5b6676",  # Schiefer
    "#8aa61c",  # Oliv
    "#a0522d",  # Braun
)

W, H = 760, 240
ML, MR, MT, MB = 56, 16, 14, 32  # Ränder (links, rechts, oben, unten)

_TIME_STEPS = (
    60,
    300,
    900,
    1800,
    3600,
    3 * 3600,
    6 * 3600,
    12 * 3600,
    86400,
    2 * 86400,
    7 * 86400,
    14 * 86400,
    30 * 86400,
    91 * 86400,
)


_COLOR_RE = re.compile(r"#[0-9a-fA-F]{3,8}")


def safe_color(c: object) -> str:
    """Nur Hex-Farben in Attribute schreiben (Schutz gegen Attribut-Injection)."""
    return c if isinstance(c, str) and _COLOR_RE.fullmatch(c) else "#5b6676"


def color(i: int) -> str:
    return PALETTE[i % len(PALETTE)]


# --------------------------------------------------------------------------- #
# Verdichtung
# --------------------------------------------------------------------------- #


def bucketize(points: list[tuple[float, float | None]], t0: float, t1: float, n: int = 480) -> list[list]:
    """Verdichtet Rohpunkte ``(t, wert)`` auf höchstens ``n`` Zeit-Eimer.

    Je Eimer bleiben Mittelwert, Minimum und Maximum erhalten – so verschwinden Spitzen
    beim Verdichten nicht (sie werden als Band gezeichnet). Leere Eimer entfallen; das
    Diagramm erkennt daran Messlücken. Liegen weniger als ``n`` Punkte vor, werden sie
    unverändert (``min = max = avg``) übernommen.
    """
    pts = [(t, v) for t, v in points if v is not None and t0 <= t <= t1]
    pts.sort(key=lambda p: p[0])
    if len(pts) <= n or t1 <= t0:
        return [[round(t, 3), v, v, v] for t, v in pts]
    # Eimer nur über die Spanne mit Messwerten legen (feinere Auflösung bei Teilzeiträumen).
    t0, t1 = pts[0][0], max(pts[-1][0], pts[0][0] + 1)
    width = (t1 - t0) / n
    acc: dict[int, list[float]] = {}
    for t, v in pts:
        idx = min(n - 1, int((t - t0) / width))
        acc.setdefault(idx, []).append(v)
    out = []
    for idx in sorted(acc):
        vals = acc[idx]
        out.append([round(t0 + (idx + 0.5) * width, 3), sum(vals) / len(vals), min(vals), max(vals)])
    return out


def merge_buckets(rows: list[list], t0: float, t1: float, n: int = 480) -> list[list]:
    """Wie :func:`bucketize`, aber für bereits verdichtete ``[t, avg, min, max]``-Punkte."""
    rows = [r for r in rows if r[1] is not None and t0 <= r[0] <= t1]
    rows.sort(key=lambda r: r[0])
    if len(rows) <= n or t1 <= t0:
        return rows
    t0, t1 = rows[0][0], max(rows[-1][0], rows[0][0] + 1)
    width = (t1 - t0) / n
    acc: dict[int, list[list]] = {}
    for r in rows:
        acc.setdefault(min(n - 1, int((r[0] - t0) / width)), []).append(r)
    out = []
    for idx in sorted(acc):
        grp = acc[idx]
        mins = [g[2] for g in grp if g[2] is not None]
        maxs = [g[3] for g in grp if g[3] is not None]
        out.append(
            [
                round(t0 + (idx + 0.5) * width, 3),
                sum(g[1] for g in grp) / len(grp),
                min(mins) if mins else None,
                max(maxs) if maxs else None,
            ]
        )
    return out


# --------------------------------------------------------------------------- #
# Achsen
# --------------------------------------------------------------------------- #


def nice_ceil(v: float) -> float:
    """Nächste "runde" Obergrenze (1, 2, 2,5, 5 × 10^n)."""
    if v <= 0:
        return 1.0
    exp = math.floor(math.log10(v))
    base = 10**exp
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * base + 1e-12:
            return m * base
    return 10 * base


def y_ticks(vmax: float, count: int = 5) -> tuple[float, list[float]]:
    top = nice_ceil(vmax * 1.05 if vmax > 0 else 1.0)
    step = nice_ceil(top / count)
    top = math.ceil(top / step - 1e-9) * step
    ticks = []
    v = 0.0
    while v <= top + 1e-9:
        ticks.append(round(v, 10))
        v += step
    return top, ticks


def _nice_step(raw: float) -> float:
    if raw <= 0:
        return 1.0
    exp = math.floor(math.log10(raw))
    base = 10**exp
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * base + 1e-12:
            return m * base
    return 10 * base


def y_scale(lo: float, hi: float, *, zero: bool = True, count: int = 5) -> tuple[float, float, list[float]]:
    """Runde Achse für den Wertebereich ``lo..hi``.

    ``zero``: Achse beginnt bei 0. Sonst wird die Untergrenze angehoben, wenn die Werte weit
    von 0 entfernt liegen (z. B. Download 230–250 Mbit/s) – Schwankungen bleiben so sichtbar.
    """
    lo, hi = min(lo, hi), max(lo, hi)
    if not zero and lo > 0 and lo > hi * 0.5:
        pad = max((hi - lo) * 0.15, hi * 0.02)
        lo = max(0.0, lo - pad)
        hi = hi + pad
    else:
        lo = 0.0
        hi = hi * 1.08 if hi > 0 else 1.0
    if hi - lo < 1e-9:
        hi = lo + 1.0
    step = _nice_step((hi - lo) / count)
    bottom = math.floor(lo / step + 1e-9) * step
    top = math.ceil(hi / step - 1e-9) * step
    ticks = []
    v = bottom
    while v <= top + 1e-9:
        ticks.append(round(v, 10))
        v += step
    return bottom, top, ticks


def _fmt_num(v: float) -> str:
    if v == 0:
        return "0"
    if abs(v) >= 100:
        s = f"{v:.0f}"
    elif abs(v) >= 10:
        s = f"{v:.1f}".rstrip("0").rstrip(".")
    else:
        s = f"{v:.2f}".rstrip("0").rstrip(".")
    return s.replace(".", ",")


def time_ticks(t0: float, t1: float, max_ticks: int = 8) -> tuple[int, list[float]]:
    span = max(1.0, t1 - t0)
    step = next((s for s in _TIME_STEPS if span / s <= max_ticks), _TIME_STEPS[-1])
    # An lokaler Zeit ausrichten (volle Stunde / Mitternacht in Europe/Berlin).
    offset = datetime.fromtimestamp(t0, TZ).utcoffset()
    off = offset.total_seconds() if offset else 0.0
    first = math.ceil((t0 + off) / step) * step - off
    ticks = []
    t = first
    while t <= t1 + 1e-6:
        ticks.append(t)
        t += step
    return step, ticks


def _fmt_tick(t: float, step: int, span: float) -> str:
    d = datetime.fromtimestamp(t, TZ)
    if step >= 86400:
        return d.strftime("%d.%m.")
    if span <= 86400:
        return d.strftime("%H:%M")
    return d.strftime("%d.%m. %H:%M")


def _tick_label(t: float, step: int, span: float, last_day: str) -> str:
    """Wie :func:`_fmt_tick`, bei Kurzzeit-Achsen aber mit Datum am ersten Tick und bei Tageswechsel."""
    d = datetime.fromtimestamp(t, TZ)
    if step < 86400 and span <= 86400 and d.strftime("%d.%m.") != last_day:
        return d.strftime("%d.%m. %H:%M")
    return _fmt_tick(t, step, span)


# --------------------------------------------------------------------------- #
# Zeichnen
# --------------------------------------------------------------------------- #


def _segments(points: list[list], gap_s: float) -> list[list[list]]:
    segs: list[list[list]] = []
    cur: list[list] = []
    last_t: float | None = None
    for p in points:
        if p[1] is None:
            continue
        if last_t is not None and p[0] - last_t > gap_s:
            segs.append(cur)
            cur = []
        cur.append(p)
        last_t = p[0]
    if cur:
        segs.append(cur)
    return segs


def _gap_threshold(points: list[list], t0: float, t1: float) -> float:
    ts = [p[0] for p in points if p[1] is not None]
    if len(ts) < 3:
        return float("inf")
    diffs = [b - a for a, b in zip(ts, ts[1:], strict=False) if b > a]
    if not diffs:
        return float("inf")
    return max(median(diffs) * 3.5, (t1 - t0) / 400)


def line_chart(
    series: list[dict],
    *,
    t0: float,
    t1: float,
    unit: str,
    threshold: float | None = None,
    threshold_label: str = "",
    band: bool = False,
    area: bool = False,
    height: int = H,
    cid: str = "c0",
    threshold_min: bool = False,
    fit: bool = True,
) -> str:
    """Zeitreihen-Diagramm als SVG.

    ``series``: ``[{"label", "color", "points": [[t, avg, min, max], ...]}]``.
    ``band`` zeichnet je Serie den Min/Max-Bereich halbtransparent (nur sinnvoll bei
    einer Serie), ``area`` füllt die Fläche unter der Linie leicht ein.

    ``fit``: x-Achse nur über die Zeitspanne mit Messwerten (innerhalb ``t0..t1``),
    y-Achse auf die Messwerte skaliert. Eine Schwelle weit außerhalb der Werte streckt
    die Achse nicht, sondern wird als Hinweis notiert; ``threshold_min`` (vereinbarte
    Mindestrate) wird dagegen immer eingezeichnet.
    """
    h = height
    pw, ph = W - ML - MR, h - MT - MB
    if t1 <= t0:
        t1 = t0 + 60

    vals: list[float] = []
    times: list[float] = []
    for s_ in series:
        for p in s_["points"]:
            if p[1] is None:
                continue
            times.append(p[0])
            vals.append(p[1])
            if band:
                vals.extend(v for v in (p[2], p[3]) if v is not None)
    has_data = bool(vals)
    if fit and times:
        d0, d1 = min(times), max(times)
        if d1 - d0 < (t1 - t0) * 0.98:
            pad = max((d1 - d0) * 0.02, 60.0)
            t0, t1 = max(t0, d0 - pad), min(t1, d1 + pad)
            if t1 <= t0:
                t0, t1 = d0 - 300, d0 + 300

    lo, hi = (min(vals), max(vals)) if vals else (0.0, 1.0)
    th_note = ""
    if threshold is not None and has_data:
        if threshold_min or hi * 0.5 <= threshold <= hi * 1.6 or (not fit):
            lo, hi = min(lo, threshold), max(hi, threshold)
        elif threshold > hi:
            th_note = f"{threshold_label} – nicht erreicht" if threshold_label else ""
    zero = unit == "%" or not fit or (threshold is not None and threshold == 0)
    bottom, top, yt = y_scale(lo, hi, zero=zero)
    if unit == "%" and top > 100 and hi <= 100:
        bottom, top, yt = 0.0, 100.0, [0.0, 20.0, 40.0, 60.0, 80.0, 100.0]

    def x(t: float) -> float:
        return ML + (t - t0) / (t1 - t0) * pw

    def y(v: float) -> float:
        return MT + ph - ((min(max(v, bottom), top) - bottom) / (top - bottom)) * ph

    out: list[str] = [
        f'<svg class="chart" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {h}" '
        f'width="{W}" height="{h}" '
        'font-family="Segoe UI, Arial, Liberation Sans, DejaVu Sans, sans-serif" font-size="11">',
        f'<rect x="{ML}" y="{MT}" width="{pw}" height="{ph}" fill="#ffffff" stroke="#c9d2db" '
        'stroke-width="0.8"/>',
    ]
    # Y-Gitter + Beschriftung
    for v in yt:
        yy = y(v)
        if bottom < v < top:
            out.append(
                f'<line x1="{ML}" y1="{yy:.1f}" x2="{ML + pw}" y2="{yy:.1f}" '
                'stroke="#e6eaef" stroke-width="0.8"/>'
            )
        out.append(
            f'<text x="{ML - 6}" y="{yy + 3.5:.1f}" text-anchor="end" fill="#5e6e7f">{_fmt_num(v)}</text>'
        )
    out.append(
        f'<text x="12" y="{MT + ph / 2:.1f}" text-anchor="middle" fill="#5e6e7f" '
        f'transform="rotate(-90 12 {MT + ph / 2:.1f})">{html.escape(unit)}</text>'
    )
    # X-Gitter + Beschriftung
    step, xt = time_ticks(t0, t1)
    last_day = ""
    for t in xt:
        xx = x(t)
        out.append(
            f'<line x1="{xx:.1f}" y1="{MT}" x2="{xx:.1f}" y2="{MT + ph}" '
            'stroke="#eef1f4" stroke-width="0.8"/>'
        )
        out.append(f'<line x1="{xx:.1f}" y1="{MT + ph}" x2="{xx:.1f}" y2="{MT + ph + 4}" stroke="#8b99a8"/>')
        label = _tick_label(t, step, t1 - t0, last_day)
        half = len(label) * 3.1
        anchor = "middle"
        if xx + half > W - 2:
            anchor = "end"
        elif xx - half < ML - 20:
            anchor = "start"
        lx = min(xx, W - 2.0) if anchor == "end" else xx
        out.append(
            f'<text x="{lx:.1f}" y="{MT + ph + 17}" text-anchor="{anchor}" fill="#5e6e7f">{label}</text>'
        )
        last_day = datetime.fromtimestamp(t, TZ).strftime("%d.%m.")

    if not has_data:
        out.append(
            f'<text x="{ML + pw / 2}" y="{MT + ph / 2}" text-anchor="middle" fill="#8b99a8" font-size="12">'
            "Keine Messwerte im Zeitraum</text>"
        )
        out.append("</svg>")
        return "".join(out)

    out.append(f'<clipPath id="{cid}"><rect x="{ML}" y="{MT}" width="{pw}" height="{ph}"/></clipPath>')
    out.append(f'<g clip-path="url(#{cid})">')
    for s in series:
        col = safe_color(s.get("color"))
        pts = s["points"]
        gap = _gap_threshold(pts, t0, t1)
        segs = _segments(pts, gap)
        for seg in segs:
            if band and len(seg) > 1:
                upper = " ".join(f"{x(p[0]):.1f},{y(p[3] if p[3] is not None else p[1]):.1f}" for p in seg)
                lower = " ".join(
                    f"{x(p[0]):.1f},{y(p[2] if p[2] is not None else p[1]):.1f}" for p in reversed(seg)
                )
                out.append(
                    f'<polygon points="{upper} {lower}" fill="{col}" fill-opacity="0.18" stroke="none"/>'
                )
            if area and len(seg) > 1:
                line = " ".join(f"{x(p[0]):.1f},{y(p[1]):.1f}" for p in seg)
                base = MT + ph
                out.append(
                    f'<polygon points="{x(seg[0][0]):.1f},{base} {line} {x(seg[-1][0]):.1f},{base}" '
                    f'fill="{col}" fill-opacity="0.07" stroke="none"/>'
                )
            if len(seg) == 1:
                p = seg[0]
                out.append(f'<circle cx="{x(p[0]):.1f}" cy="{y(p[1]):.1f}" r="2.2" fill="{col}"/>')
            else:
                line = " ".join(f"{x(p[0]):.1f},{y(p[1]):.1f}" for p in seg)
                out.append(
                    f'<polyline points="{line}" fill="none" stroke="{col}" stroke-width="1.8" '
                    'stroke-linejoin="round" stroke-linecap="round"/>'
                )
        n_pts = sum(1 for p in pts if p[1] is not None)
        if 1 < n_pts <= 60:
            for p in pts:
                if p[1] is not None:
                    out.append(
                        f'<circle cx="{x(p[0]):.1f}" cy="{y(p[1]):.1f}" r="2.1" fill="#fff" '
                        f'stroke="{col}" stroke-width="1.3"/>'
                    )
    out.append("</g>")

    if th_note:
        out.append(
            f'<text x="{ML + pw - 6}" y="{MT + 13}" text-anchor="end" fill="#8a600a" font-size="10">'
            f"{html.escape(th_note)}</text>"
        )
    if threshold is not None and bottom <= threshold <= top and not th_note:
        ty = y(threshold)
        out.append(
            f'<line x1="{ML}" y1="{ty:.1f}" x2="{ML + pw}" y2="{ty:.1f}" stroke="#c98e12" '
            'stroke-width="1" stroke-dasharray="5 3"/>'
        )
        if threshold_label:
            lw = len(threshold_label) * 5.6 + 8
            ly = ty - 15 if ty - 15 > MT else ty + 3
            out.append(
                f'<rect x="{ML + pw - lw - 2:.1f}" y="{ly:.1f}" width="{lw:.1f}" height="13" rx="2" '
                'fill="#ffffff" fill-opacity="0.92" stroke="#e8d4a8" stroke-width="0.6"/>'
            )
            out.append(
                f'<text x="{ML + pw - 6}" y="{ly + 9.5:.1f}" text-anchor="end" fill="#8a600a" font-size="10">'
                f"{html.escape(threshold_label)}</text>"
            )
    out.append("</svg>")
    return "".join(out)

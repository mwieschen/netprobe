"""Kundenbericht: reine Bausteine (Diagramm, Kennzahlen, Ausfälle, Bewertung) und API-Ablauf
Vorschau → Erzeugen → Kontrolle."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.services import report_charts as rc
from app.services import report_spec as rs

TH = {
    "loss_warn_pct": 1.0,
    "latency_warn_ms": 100.0,
    "jitter_warn_ms": 30.0,
    "udp_loss_warn_pct": 1.0,
    "tcp_retrans_warn": 100,
    "mtu_info_below": 1500,
    "retrans_warn_pct": 0.5,
    "retrans_alert_pct": 1.0,
}


# --------------------------------------------------------------------------- #
# Diagramme
# --------------------------------------------------------------------------- #


def test_bucketize_keeps_extremes():
    pts = [(float(i), 10.0) for i in range(1000)]
    pts[500] = (500.0, 400.0)  # Spitze darf beim Verdichten nicht verschwinden
    out = rc.bucketize(pts, 0, 1000, n=100)
    assert len(out) == 100
    assert max(p[3] for p in out) == 400.0
    assert min(p[2] for p in out) == 10.0


def test_merge_buckets_passthrough_when_small():
    rows = [[1.0, 2.0, 1.0, 3.0], [2.0, 4.0, 4.0, 4.0]]
    assert rc.merge_buckets(rows, 0, 10, n=10) == rows


def test_y_ticks_are_round():
    top, ticks = rc.y_ticks(37.3)
    assert top >= 37.3
    assert ticks[0] == 0 and ticks[-1] == top
    assert all(t * 10 == int(t * 10) for t in ticks)


def test_line_chart_breaks_on_gaps_and_draws_threshold():
    pts = [[float(t), 10.0, 9.0, 11.0] for t in range(0, 600, 60)]
    pts += [[float(t), 12.0, 11.0, 13.0] for t in range(3600, 4200, 60)]  # Lücke von ~50 min
    svg = rc.line_chart(
        [{"label": "a", "color": "#123456", "points": pts}],
        t0=0,
        t1=4200,
        unit="ms",
        threshold=11.5,
        threshold_label="Schwelle",
        band=True,
        cid="x1",
    )
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert svg.count("<polyline") == 2  # zwei Segmente wegen der Lücke
    assert "stroke-dasharray" in svg and "Schwelle" in svg
    assert 'clip-path="url(#x1)"' in svg


def test_line_chart_without_data():
    svg = rc.line_chart([{"label": "a", "color": "#000", "points": []}], t0=0, t1=100, unit="%")
    assert "Keine Messwerte" in svg


# --------------------------------------------------------------------------- #
# Kennzahlen / Ausfälle / Tabelle
# --------------------------------------------------------------------------- #


def _wan_rec(t: float, ok: bool, rtt: float | None = 20.0, loss: float = 0.0) -> dict:
    v = {"loss": [loss] * 3}
    if rtt is not None:
        v["rtt"] = [rtt, rtt - 1, rtt + 1]
    return {"t": t, "ok": ok, "w": 1, "lost": None, "v": v, "note": "" if ok else "Timeout"}


def test_compute_stats_availability_and_metrics():
    recs = [_wan_rec(i * 60, ok=i not in (3, 4)) for i in range(10)]
    st = rs.compute_stats(rs.TYPES["wan"], recs)
    assert st["count"] == 10
    assert st["availability"] == 80.0
    assert st["rtt.avg"] == pytest.approx(20.0)
    assert st["rtt.min"] == 19.0 and st["rtt.max"] == 21.0


def test_compute_stats_packet_based():
    recs = [
        {"t": 0, "ok": True, "w": 60, "lost": 0, "v": {"rtt": [10, 9, 12]}},
        {"t": 60, "ok": False, "w": 60, "lost": 60, "v": {}},
        {"t": 120, "ok": True, "w": 60, "lost": 6, "v": {"rtt": [20, 15, 30]}},
    ]
    st = rs.compute_stats(rs.TYPES["ping"], recs)
    assert st["count"] == 180 and st["lost"] == 66
    assert st["loss_pct"] == pytest.approx(36.667, abs=0.01)
    assert st["rtt.avg"] == pytest.approx(15.0)  # gewichtet nach Paketen
    assert st["rtt.max"] == 30


def test_detect_outages_merges_consecutive_failures():
    recs = [_wan_rec(i * 60, ok=i not in (3, 4, 8)) for i in range(10)]
    outs = rs.detect_outages(rs.TYPES["wan"], recs)
    assert len(outs) == 2
    assert outs[0]["from"] == 180 and outs[0]["until"] == 300 and outs[0]["n"] == 2
    assert outs[0]["duration_s"] == 120


def test_detect_outages_open_end():
    recs = [_wan_rec(0, True), _wan_rec(60, False), _wan_rec(120, False)]
    outs = rs.detect_outages(rs.TYPES["wan"], recs)
    assert outs[0]["until"] is None and outs[0]["duration_s"] == 120  # + typischer Abstand


def test_build_table_single_and_period():
    few = [_wan_rec(i * 60, True) for i in range(5)]
    t = rs.build_table(rs.TYPES["wan"], few, 0, 300)
    assert t["mode"] == "single" and len(t["rows"]) == 5 and t["rows"][0]["cells"][1] == "OK"
    many = [_wan_rec(i * 60, i % 50 != 0) for i in range(2 * 24 * 60)]
    t = rs.build_table(rs.TYPES["wan"], many, 0, 2 * 86400)
    assert t["mode"] == "period" and t["period_s"] == 3600
    assert 40 <= len(t["rows"]) <= 62


def test_evaluate_and_overall():
    stats = {"count": 1000, "loss_pct": 7.5, "rtt.avg": 20.0}
    fs = rs.evaluate("ping", "Router", stats, [], TH, {})
    assert fs[0]["severity"] == "critical"
    assert rs.overall(fs, True)["level"] == "fail"
    ok = rs.evaluate("ping", "Router", {"count": 10, "loss_pct": 0.0, "rtt.avg": 5.0}, [], TH, {})
    assert ok == [{"severity": "ok", "title": "Router: unauffällig", "detail": ""}]
    assert rs.overall(ok, True)["level"] == "ok"
    assert rs.overall([], False)["level"] == "warn"


def test_evaluate_speedtest_contract():
    st = {"count": 5, "availability": 100.0, "down.avg": 40.0, "down_share": 40.0, "below_90": 5}
    fs = rs.evaluate("speedtest", "Anschluss", st, [], TH, {"expected_down": 100})
    assert any(f["severity"] == "critical" and "Download" in f["title"] for f in fs)


def test_fmt_german():
    assert rs.fmt("ms", 12.345) == "12,3 ms"
    assert rs.fmt("pct", 0.05) == "0,050 %"
    assert rs.fmt("int", 12345) == "12.345"
    assert rs.fmt_duration(3725) == "1 h 2 min"


# --------------------------------------------------------------------------- #
# API-Ablauf
# --------------------------------------------------------------------------- #


@pytest.fixture
def report_data():
    from app.core.timeutils import utcnow
    from app.db.session import session_scope
    from app.models.ping import PingJob, PingSample
    from app.models.speedtest import SpeedtestResult
    from app.models.wan import WanResult, WanTarget

    now = utcnow()
    with session_scope() as db:
        tgt = WanTarget(name="Kundenrouter", host="192.0.2.1")
        tgt2 = WanTarget(name="Cloudflare", host="1.1.1.1")
        job = PingJob(name="Gateway", host="192.0.2.254", status="stopped")
        db.add_all([tgt, tgt2, job])
        db.flush()
        for i in range(120):
            ts = now - timedelta(minutes=120 - i)
            ok = not (40 <= i < 45)
            db.add(
                WanResult(
                    target_id=tgt.id,
                    ts=ts,
                    ok=ok,
                    loss_pct=0.0 if ok else 100.0,
                    rtt_min=9.0,
                    rtt_avg=10.0 + i % 5,
                    rtt_max=15.0,
                    jitter_ms=1.0,
                )
            )
            db.add(
                WanResult(
                    target_id=tgt2.id,
                    ts=ts,
                    ok=True,
                    loss_pct=0.0,
                    rtt_min=4.0,
                    rtt_avg=5.0,
                    rtt_max=6.0,
                    jitter_ms=0.5,
                )
            )
            db.add(PingSample(job_id=job.id, ts=ts, rtt_ms=3.0 if i % 30 else None, ok=bool(i % 30)))
        for i in range(3):
            db.add(
                SpeedtestResult(
                    ts=now - timedelta(minutes=30 * (i + 1)),
                    ok=True,
                    download_mbps=80.0 + i,
                    upload_mbps=30.0,
                    ping_ms=12.0,
                    jitter_ms=1.0,
                    server_name="Testserver",
                )
            )
        ids = {"wan": str(tgt.id), "wan2": str(tgt2.id), "ping": str(job.id)}
    return now, ids


def _config(now, ids, **extra) -> dict:
    cfg = {
        "title": "Prüfbericht Netzwerkqualität",
        "customer": "Muster GmbH <Test>",
        "location": "Zentrale",
        "conclusion": "Ausfall am Vormittag.\n\nEmpfehlung: Router tauschen.",
        "start": (now - timedelta(hours=3)).isoformat(),
        "end": now.isoformat(),
        "blocks": [
            {
                "type": "wan",
                "id": ids["wan"],
                "fields": ["count", "availability", "rtt.avg"],
                "charts": ["rtt", "loss"],
                "table": True,
                "comment": "Router im Keller",
            },
            {"type": "ping", "id": ids["ping"], "fields": ["loss_pct"], "charts": ["rtt"]},
            {
                "type": "speedtest",
                "id": "all",
                "fields": ["down.avg", "down_share"],
                "charts": ["down"],
                "params": {"expected_down": 100},
            },
        ],
        "overlays": [
            {
                "title": "Latenz im Vergleich",
                "series": [
                    {"type": "wan", "id": ids["wan"], "metric": "rtt"},
                    {"type": "wan", "id": ids["wan2"], "metric": "rtt"},
                    {"type": "ping", "id": ids["ping"], "metric": "rtt"},
                ],
            }
        ],
    }
    cfg.update(extra)
    return cfg


def test_catalog_lists_sources(admin, report_data):
    r = admin.get("/api/reports/custom/catalog?range=24h")
    assert r.status_code == 200, r.text
    body = r.json()
    types = {t["type"] for t in body["types"]}
    assert {"ping", "wan", "speedtest", "wachtl", "traceroute"} <= types
    wan = next(s for s in body["sources"] if s["type"] == "wan")
    counts = {i["name"]: i["count"] for i in wan["items"]}
    assert counts["Kundenrouter"] >= 120


def test_preview_create_verify(admin, report_data):
    now, ids = report_data
    r = admin.post("/api/reports/custom/preview", json=_config(now, ids))
    assert r.status_code == 200, r.text
    prev = r.json()
    html = prev["html"]
    assert "ENTWURF" in html
    assert "Muster GmbH &lt;Test&gt;" in html  # escaped
    assert "Latenz im Vergleich" in html and "Einzeldarstellung" in html
    assert html.count("<svg") >= 3 + 3 + 1  # Overlay + 3 Einzel + Blockdiagramme
    assert "Ausfälle" in html and "Anmerkung des Prüfers" in html
    assert prev["verdict"]["level"] in ("warn", "fail")  # 5 Fehlmessungen + Speedtest unter Vertrag

    r = admin.post("/api/reports/custom", json=_config(now, ids))
    assert r.status_code == 201, r.text
    rep = r.json()
    assert rep["kind"] == "custom" and rep["report_no"].startswith("NP-")
    assert len(rep["sha256"]) == 64
    assert rep["config"]["blocks"][0]["type"] == "wan"

    html_file = admin.get(rep["html_url"])
    assert html_file.status_code == 200
    assert rep["sha256"] in html_file.text and rep["report_no"] in html_file.text
    assert "ENTWURF" not in html_file.text

    v = admin.get(f"/api/reports/{rep['id']}/verify").json()
    assert v["ok"] and v["data_ok"] and v["html_ok"]

    # Manipulation der gespeicherten Messdaten wird erkannt
    from app.db.session import session_scope
    from app.models.report import Report
    from app.services.report_service import report_paths

    with session_scope() as db:
        row = db.get(Report, rep["id"])
        row.data_json = row.data_json.replace('"Zentrale"', '"Filiale"')
    v = admin.get(f"/api/reports/{rep['id']}/verify").json()
    assert not v["data_ok"] and not v["ok"]

    html_path, _ = report_paths(rep["id"])
    html_path.write_text(html_path.read_text(encoding="utf-8") + "<!-- x -->", encoding="utf-8")
    v = admin.get(f"/api/reports/{rep['id']}/verify").json()
    assert not v["html_ok"]

    lst = admin.get("/api/reports").json()
    assert any(x["id"] == rep["id"] and x["verdict"] for x in lst)


def test_overlay_unit_mismatch_rejected(admin, report_data):
    now, ids = report_data
    cfg = _config(
        now,
        ids,
        overlays=[
            {
                "series": [
                    {"type": "wan", "id": ids["wan"], "metric": "rtt"},
                    {"type": "wan", "id": ids["wan"], "metric": "loss"},
                ]
            }
        ],
    )
    r = admin.post("/api/reports/custom/preview", json=cfg)
    assert r.status_code == 400 and "gleicher Einheit" in r.json()["detail"]


def test_invalid_range_and_empty(admin, report_data):
    now, ids = report_data
    r = admin.post(
        "/api/reports/custom/preview",
        json=_config(now, ids, start=now.isoformat(), end=(now - timedelta(hours=1)).isoformat()),
    )
    assert r.status_code == 400
    r = admin.post("/api/reports/custom/preview", json=_config(now, ids, blocks=[], overlays=[]))
    assert r.status_code == 400


def test_profile_roundtrip(admin):
    r = admin.put("/api/reports/custom/profile", json={"company": "IT-Service Muster", "tester": "M. Muster"})
    assert r.status_code == 200
    assert admin.get("/api/reports/custom/profile").json()["company"] == "IT-Service Muster"


def test_percent_axis_capped_at_100():
    pts = [[0.0, 50.0, 0.0, 100.0], [60.0, 0.0, 0.0, 0.0]]
    svg = rc.line_chart([{"label": "a", "color": "#000", "points": pts}], t0=0, t1=60, unit="%", band=True)
    assert ">100<" in svg and ">200<" not in svg


def test_build_table_marks_below_minimum():
    recs = [
        {"t": 0, "ok": True, "w": 1, "v": {"down": [80.0] * 3}},
        {"t": 60, "ok": True, "w": 1, "v": {"down": [240.0] * 3}},
    ]
    t = rs.build_table(rs.TYPES["speedtest"], recs, 0, 120, minimums={"down": 225.0})
    assert [r["level"] for r in t["rows"]] == ["warn", "ok"]


def test_render_sanitizes_color_and_class():
    assert rc.safe_color("#1f5fbf") == "#1f5fbf"
    assert rc.safe_color('red" onload="x') == "#5b6676"
    svg = rc.line_chart(
        [{"label": "a", "color": '"><script>', "points": [[0.0, 1.0, 1.0, 1.0]]}], t0=0, t1=60, unit="ms"
    )
    assert "<script>" not in svg


def test_chart_fits_to_data_span_and_ignores_far_threshold():
    day = 86400.0
    pts = [[5 * day + i * 60.0, 20.0 + (i % 3), 18.0, 25.0] for i in range(600)]
    svg = rc.line_chart(
        [{"label": "a", "color": "#1f5fbf", "points": pts}],
        t0=0.0,
        t1=7 * day,
        unit="ms",
        threshold=100.0,
        threshold_label="Schwelle 100 ms",
    )
    assert "nicht erreicht" in svg  # Schwelle streckt die Achse nicht
    assert ">100<" not in svg
    # x-Achse beginnt am ersten Messwert, nicht am Berichtsbeginn
    assert ">01.01.<" not in svg


def test_y_scale_lifts_baseline_for_values_far_from_zero():
    bottom, top, ticks = rc.y_scale(230.0, 260.0, zero=False)
    assert bottom > 0 and top >= 260 and ticks[0] == bottom
    assert rc.y_scale(230.0, 260.0, zero=True)[0] == 0.0


def test_min_threshold_always_drawn():
    pts = [[i * 3600.0, 80.0, 80.0, 80.0] for i in range(10)]
    svg = rc.line_chart(
        [{"label": "d", "color": "#1f5fbf", "points": pts}],
        t0=0.0,
        t1=36000.0,
        unit="Mbit/s",
        threshold=250.0,
        threshold_label="vereinbart",
        threshold_min=True,
    )
    assert "stroke-dasharray" in svg and "nicht erreicht" not in svg


def test_auto_profile_detects_private_targets():
    assert rs.auto_profile("192.168.1.20") == "lan"
    assert rs.auto_profile("Standort Zentrale · Ziel 10.0.0.5") == "lan"
    assert rs.auto_profile("172.20.1.1:5060") == "lan"
    assert rs.auto_profile("pbx.example.com (SIP 5060/UDP)") == "wan"
    assert rs.auto_profile("1.1.1.1") == "wan"
    assert rs.auto_profile("203.0.113.1") == "wan"
    assert rs.auto_profile("fe80::1") == "lan"


def test_lan_profile_flags_latency_that_wan_accepts():
    base = dict(TH)
    stats = {"count": 100, "ok": 100, "rtt.avg": 20.0, "loss_pct": 0.0, "jitter.avg": 1.0}
    _, th_wan = rs.profile_thresholds(base, "ping", {"profile": "wan"}, "192.168.1.20")
    _, th_lan = rs.profile_thresholds(base, "ping", {}, "192.168.1.20")
    assert not [
        f for f in rs.evaluate("ping", "T", stats, [], th_wan, {}) if f["severity"] in ("warning", "critical")
    ]
    sev = {f["severity"] for f in rs.evaluate("ping", "T", stats, [], th_lan, {})}
    assert "warning" in sev
    stats["rtt.avg"] = 40.0
    assert "critical" in {f["severity"] for f in rs.evaluate("ping", "T", stats, [], th_lan, {})}


def test_custom_profile_and_param_validation(admin):
    prof, th = rs.profile_thresholds(dict(TH), "wan", {"profile": "custom", "custom_latency_warn_ms": 3}, "x")
    assert prof == "custom" and th["latency_warn_ms"] == 3.0
    r = admin.post(
        "/api/reports/custom/preview",
        json={
            "start": "2026-01-01T00:00:00Z",
            "end": "2026-01-02T00:00:00Z",
            "blocks": [{"type": "ping", "id": "1", "params": {"profile": "evil"}}],
        },
    )
    assert r.status_code == 400 and "Bewertungsprofil" in r.json()["detail"]

"""Ziele des Masters auf Probes messen und deren Ergebnisse beim Master speichern.

Master und Probe sind hier dieselbe App mit einer Datenbank: Zum Ziel des Masters (``device_id``)
entsteht daneben die Kopie der Probe (``master_id``).
"""

from __future__ import annotations

import datetime as dt
import threading

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.core.timeutils import utcnow
from app.db.session import session_scope
from app.models.health_check import HealthCheckResult, HealthProbe
from app.models.ping import PingAggregate, PingJob, PingSample
from app.models.retransmission import RetransmissionTarget, RetransmissionTest, RetransmissionTimelinePoint
from app.models.speedtest import SpeedtestResult
from app.models.traceroute import Traceroute, TracerouteHop, TracerouteTarget
from app.models.voip import VoipServer, VoipTest
from app.models.wan import WanResult, WanTarget
from app.services import device_sync, probe_agent, probe_hub, probe_link
from tests.test_probes import create, master  # noqa: F401 - Fixture

MODELS = (WanTarget, PingJob, VoipServer, TracerouteTarget, HealthProbe)


@pytest.fixture
def probe(admin, master):  # noqa: F811
    """Gekoppelte Probe → ihre ID."""
    made = create(admin, master, name="Lager")
    assert admin.post("/api/remote-probes/link", json={"code": made["code"]}).status_code == 200
    probe_agent.agent.step()
    yield made["probe"]["id"]
    with session_scope() as db:
        for m in (*MODELS, Traceroute, SpeedtestResult, RetransmissionTest):
            for row in db.execute(select(m)).scalars():
                db.delete(row)


def step(push=True):
    if push:
        probe_agent.agent._next_push = 0.0
    probe_agent.agent.step()
    assert probe_agent.agent.error is None


def add_wan(admin, devices, name="DNS"):
    body = {"name": name, "host": "1.1.1.1", "interval_s": 60, "devices": devices}
    r = admin.post("/api/wan/targets", json=body)
    assert r.status_code == 201, r.text
    rows = [t for t in admin.get("/api/wan/targets").json() if t["name"] == name]
    return {t["device_id"] or 0: t["id"] for t in rows}


def copy_of(model, master_id):
    with session_scope() as db:
        row = db.execute(select(model).where(model.master_id == master_id)).scalar_one_or_none()
        return row.id if row else None


def test_target_travels_to_the_probe_and_results_back(admin, probe):
    ids = add_wan(admin, [0, probe])
    assert set(ids) == {0, probe}
    assert admin.get("/api/remote-probes").json()[0]["settings_state"] == "pending"
    step()
    local = copy_of(WanTarget, ids[probe])
    assert local and copy_of(WanTarget, ids[0]) is None
    step()
    assert admin.get("/api/remote-probes").json()[0]["settings_state"] == "current"
    # Der Master misst nur sein eigenes Ziel, die Probe ihre Kopie
    from app.workers.scheduler import scheduler_service

    jobs = {j.id for j in scheduler_service.scheduler.get_jobs()}
    assert {f"wan_target_{ids[0]}", f"wan_target_{local}"} <= jobs and f"wan_target_{ids[probe]}" not in jobs

    now = utcnow()
    with session_scope() as db:
        for i in range(3):
            db.add(WanResult(target_id=local, ts=now + dt.timedelta(seconds=i), ok=True, rtt_avg=10.0 + i))
    url = f"/api/wan/targets/{ids[probe]}/results?range=all"
    step()
    assert [r["rtt_avg"] for r in admin.get(url).json()] == [12.0, 11.0, 10.0]
    # Antwort verloren: Stand wird erfragt, nichts doppelt gespeichert
    probe_agent.agent._cursors = None
    step()
    probe_agent.agent._cursors = {}
    step()
    assert len(admin.get(url).json()) == 3

    # Kopie auf der Probe ist gesperrt
    assert admin.patch(f"/api/wan/targets/{local}", json={"enabled": False}).status_code == 409
    assert admin.delete(f"/api/wan/targets/{local}").status_code == 409
    # Änderung und Löschen am Master kommen an
    admin.patch(f"/api/wan/targets/{ids[probe]}", json={"interval_s": 120})
    step()
    with session_scope() as db:
        assert db.get(WanTarget, local).interval_s == 120
    admin.delete(f"/api/wan/targets/{ids[probe]}")
    step()
    assert copy_of(WanTarget, ids[probe]) is None


def test_outage_is_filled_up_later(admin, probe, monkeypatch):
    ids = add_wan(admin, [probe])
    step()
    local = copy_of(WanTarget, ids[probe])
    with session_scope() as db:
        db.add(WanResult(target_id=local, ts=utcnow(), ok=False, error="weg"))
    real = probe_link.request

    def broken(address, pin, path, *a, **kw):
        if path == "/results":
            raise probe_link.LinkError("weg")
        return real(address, pin, path, *a, **kw)

    monkeypatch.setattr(probe_link, "request", broken)
    probe_agent.agent._next_push = 0.0
    probe_agent.agent.step()
    assert "noch nicht abgeliefert" in probe_agent.agent.error
    monkeypatch.setattr(probe_link, "request", real)
    monkeypatch.setattr(device_sync, "MAX_ROWS", 1)
    with session_scope() as db:
        db.add(WanResult(target_id=local, ts=utcnow() + dt.timedelta(seconds=1), ok=True))
    step()
    assert len(admin.get(f"/api/wan/targets/{ids[probe]}/results?range=all").json()) == 2


def test_every_kind_survives_the_transfer(admin, probe):
    bodies = {
        "ping": ("/api/ping/jobs", {"host": "10.0.0.1", "interval_s": 5}),
        "voip": ("/api/voip/servers", {"host": "pbx.local"}),
        "traceroute": ("/api/traceroute/targets", {"host": "9.9.9.9"}),
        "health": (
            "/api/health-checks",
            {"check_type": "dns", "target": "a.de", "params": {"server": "::1"}},
        ),
    }
    ids = {}
    for kind, (url, body) in bodies.items():
        r = admin.post(url, json={"name": kind, "devices": [probe], **body})
        assert r.status_code == 201, r.text
        assert r.json()["device_id"] == probe
        ids[kind] = r.json()["id"]
    from app.services.ping_manager import ping_manager

    assert not ping_manager.is_running(ids["ping"])
    step()
    local = {k: copy_of(device_sync.KINDS[k].target, i) for k, i in ids.items()}
    now = utcnow()
    hop = TracerouteHop(hop_number=1, ip="10.0.0.1", latency_avg_ms=1.5)
    with session_scope() as db:
        assert db.get(HealthProbe, local["health"]).params_json == '{"server": "::1"}'
        db.add(PingSample(job_id=local["ping"], ts=now, rtt_ms=4.5, ok=True))
        ports = '[{"port": 443, "ok": true}]'
        db.add(VoipTest(server_id=local["voip"], ts=now, ok=True, webrtc_results_json=ports))
        db.add(Traceroute(target_id=local["traceroute"], target="9.9.9.9", ts=now, hops=[hop]))
        db.add(HealthCheckResult(probe_id=local["health"], ts=now, ok=True, details_json='{"a": 1}'))
        db.add(SpeedtestResult(ts=now, ok=True, download_mbps=99.0))
        test = RetransmissionTest(ts=now, interface="eth0", duration_s=5, status="done")
        test.targets = [RetransmissionTarget(target_ip="1.1.1.1", retransmissions=3)]
        test.timeline = [RetransmissionTimelinePoint(t_offset_s=0)]
        db.add(test)
        db.add(RetransmissionTest(ts=now + dt.timedelta(seconds=1), interface="eth0", duration_s=5))
    step()
    with session_scope() as db:
        # die Probe dieses Tests misst nebenher wirklich: nur der eingetragene Wert zählt
        rtts = db.execute(select(PingSample.rtt_ms).where(PingSample.job_id == ids["ping"])).scalars().all()
        assert 4.5 in rtts
        voip = db.execute(select(VoipTest).where(VoipTest.server_id == ids["voip"])).scalars().all()
        assert any('"port": 443' in v.webrtc_results_json for v in voip)
        tr = db.execute(select(Traceroute).where(Traceroute.device_id == probe)).scalar_one()
        assert tr.target_id == ids["traceroute"] and tr.hops[0].latency_avg_ms == 1.5
        rt = db.execute(select(RetransmissionTest).where(RetransmissionTest.device_id == probe)).scalar_one()
        assert rt.status == "done" and rt.targets[0].retransmissions == 3 and len(rt.timeline) == 1
    assert admin.get(f"/api/health-checks/{ids['health']}/history?range=all").json()[0]["details"] == {"a": 1}
    assert admin.get(f"/api/speedtest/results?range=all&device={probe}").json()[0]["download_mbps"] == 99.0
    assert all(r["device_id"] is None for r in admin.get("/api/speedtest/results?range=all").json())


def test_report_lists_each_device(admin, probe):
    ids = add_wan(admin, [0, probe], name="Google")
    now = utcnow()
    with session_scope() as db:
        for tid in ids.values():
            db.add(WanResult(target_id=tid, ts=now, ok=True, rtt_avg=5.0))
        db.add(SpeedtestResult(ts=now, ok=True, download_mbps=50.0, device_id=probe))
        db.add(Traceroute(target="8.8.8.8", ts=now, device_id=probe, dest_reached=True))
        db.flush()
        from app.services import customer_report, fault_service

        since, until = now - dt.timedelta(hours=1), now + dt.timedelta(hours=1)
        groups = {g["type"]: g["items"] for g in customer_report.list_sources(db, since, until)}
        assert {"Google", "Google · Lager"} <= {i["name"] for i in groups["wan"]}
        for kind in ("speedtest", "traceroute"):
            item = next(i for i in groups[kind] if i.get("device") == "Lager")
            name, _d, recs, *_ = customer_report.collect_source(db, kind, item["id"], since, until)
            assert name.endswith("· Lager") and len(recs) == 1
        # Fehlersuche bewertet von hier aus: Werte der Probe zählen dort nicht als eigene
        hist = fault_service.collect_history(db, since, until, {}, [], {})
        assert "Lager" not in str(hist["items"])


def test_matrix_switches_devices(admin, probe):
    ids = add_wan(admin, [0], name="Matrix")

    def row():
        return next(r for r in admin.get("/api/remote-probes/matrix").json() if r["name"] == "Matrix")

    def put(**kw):
        r = admin.put("/api/remote-probes/matrix", json={"kind": "wan", "id": ids[0], **kw})
        assert r.status_code == 200, r.text

    assert set(row()["devices"]) == {"0"}
    put(device=probe, enabled=True)
    member = row()["devices"][str(probe)]
    assert member["enabled"]
    # Ausschalten behält Ziel und Verlauf, erneutes Einschalten legt kein zweites an
    put(device=probe, enabled=False)
    assert row()["devices"][str(probe)] == {"id": member["id"], "enabled": False}
    put(device=probe, enabled=True)
    assert row()["devices"][str(probe)] == member
    put(device=0, enabled=False)
    assert row()["devices"]["0"]["enabled"] is False

    r = admin.put("/api/remote-probes/matrix", json={"kind": "speedtest", "device": probe, "enabled": True})
    speed = next(x for x in r.json() if x["kind"] == "speedtest")
    assert speed["devices"][str(probe)]["enabled"]
    with session_scope() as db:
        p = db.get(probe_hub.RemoteProbe, probe)
        assert probe_hub.settings_for(db, p)["values"]["speedtest_enabled"] is True
    unknown = {"kind": "wan", "id": ids[0], "device": 999, "enabled": True}
    assert admin.put("/api/remote-probes/matrix", json=unknown).status_code == 404
    unknown = {"name": "x", "host": "a", "devices": [999]}
    assert admin.post("/api/wan/targets", json=unknown).status_code == 400


def test_run_now_on_the_probe(admin, probe, monkeypatch):
    ids = add_wan(admin, [probe], name="Jetzt")
    step()

    def fake(db, target):
        db.add(WanResult(target_id=target.id, ok=True, rtt_avg=7.0))
        db.flush()

    monkeypatch.setattr(probe_agent.wan_service, "run_target", fake)
    stop = threading.Event()

    def poll():
        while not stop.is_set():
            probe_agent.agent.step()
            stop.wait(0.05)

    th = threading.Thread(target=poll, daemon=True)
    th.start()
    try:
        r = admin.post(f"/api/wan/targets/{ids[probe]}/run")
    finally:
        stop.set()
        th.join(5)
    assert r.status_code == 201, r.text
    assert r.json()["rtt_avg"] == 7.0 and r.json()["target_id"] == ids[probe]
    with session_scope() as db:
        p = db.get(probe_hub.RemoteProbe, probe)
        p.last_seen = p.last_seen - dt.timedelta(minutes=5)
    r = admin.post(f"/api/wan/targets/{ids[probe]}/run")
    assert r.status_code == 409 and "nicht verbunden" in r.json()["detail"]


def test_bad_deliveries_are_dropped(admin, probe):
    ids = add_wan(admin, [0, probe])
    ts = utcnow().isoformat()
    good = {"ts": ts, "ok": True}
    with session_scope() as db:
        # fremdes Ziel, unbekanntes Ziel
        assert device_sync.ingest(db, probe, "wan", ids[0], [good]) == 0
        assert device_sync.ingest(db, probe, "wan", 10**9, [good]) == 0
        bad = [{}, {"ts": "gestern", "ok": True}, {"ts": ts, "ok": True, "rtt_avg": float("nan")}]
        future = {"ts": (utcnow() + dt.timedelta(days=9)).isoformat(), "ok": True}
        assert device_sync.ingest(db, probe, "wan", ids[probe], [*bad, future, good]) == 1
        row = {"ts": ts, "ok": True, "source": "manual", "details_json": "[]"}
        with pytest.raises(ValueError):
            device_sync._ROWS["health"].model_validate(row)
        with pytest.raises(ValueError):
            link = {"since": "x"}
            device_sync.store_targets(db, link, "r", [{"kind": "wan", "id": 1, "config": {"name": "a"}}])


@pytest.mark.parametrize(
    ("kind", "column", "bad"),
    [
        ("voip", "webrtc_results_json", '["x"]'),
        ("voip", "webrtc_results_json", '[{"port": "viele", "ok": true}]'),
        ("retransmission", "target_ips", "kein JSON"),
        ("retransmission", "target_ips", "[1]"),
        ("health", "details_json", '{"a": NaN}'),
        ("health", "details_json", '{"a":' * 300 + "1" + "}" * 300),
    ],
)
def test_malformed_json_is_rejected(kind, column, bad):
    row = {
        "voip": {"ok": True, "source": "manual"},
        "retransmission": {"interface": "eth0", "duration_s": 5},
        "health": {"ok": True, "source": "manual"},
    }[kind]
    with pytest.raises(ValidationError) as exc:
        device_sync._ROWS[kind].model_validate({**row, "ts": utcnow().isoformat(), column: bad})
    assert column in {e["loc"][0] for e in exc.value.errors()}


def test_nested_details_and_analysis_columns():
    shape = device_sync._JSON_COLUMNS["details_json"]
    server = {"server": "1.1.1.1", "ok": True, "records": ["1.2.3.4"], "ms": 3.5, "error": None}
    shape.validate_python({"record_type": "A", "expected": None, "servers": [server]})
    shape.validate_python({"servers": {"1.1.1.1": server}})
    assert not {f for f in device_sync._ROWS["voip"].model_fields if "analysis" in f}


def test_broken_stored_json_does_not_block_the_page(admin):
    with session_scope() as db:
        server = VoipServer(name="kaputt", host="pbx")
        db.add(server)
        db.flush()
        db.add(VoipTest(server_id=server.id, ok=True, webrtc_results_json='["x"]'))
        test = RetransmissionTest(interface="eth0", duration_s=5, target_ips="kein JSON")
        db.add(test)
        db.flush()
        sid, tid = server.id, test.id
    row = next(s for s in admin.get("/api/voip/servers").json() if s["id"] == sid)
    assert row["last_test"]["webrtc_results"] == []
    assert admin.get(f"/api/retransmission/tests/{tid}").json()["configured_targets"] == []
    with session_scope() as db:
        db.delete(db.get(VoipServer, sid))
        db.delete(db.get(RetransmissionTest, tid))


def test_late_pings_are_aggregated_completely(admin, probe):
    from app.workers.aggregation import aggregate_ping_samples

    body = {"name": "p", "host": "10.0.0.1", "devices": [probe]}
    job = admin.post("/api/ping/jobs", json=body).json()["id"]
    start = dt.datetime(2026, 1, 1, 12, 0, tzinfo=dt.UTC)

    def add(*seconds):
        with session_scope() as db:
            for s in seconds:
                db.add(PingSample(job_id=job, ts=start + dt.timedelta(seconds=s), rtt_ms=1.0, ok=True))
        aggregate_ping_samples()
        with session_scope() as db:
            q = select(PingAggregate.count).where(PingAggregate.job_id == job)
            return list(db.execute(q.order_by(PingAggregate.bucket_ts)).scalars())

    assert add(0, 100) == []  # Rest des Buckets ist noch unterwegs
    assert add(200, 310) == [3]


def test_removing_or_unlinking_keeps_the_history(admin, probe):
    ids = add_wan(admin, [probe], name="Bleibt")
    step()
    local = copy_of(WanTarget, ids[probe])
    admin.delete("/api/remote-probes/link")
    with session_scope() as db:
        row = db.get(WanTarget, local)
        assert row.master_id is None and row.enabled is False
        db.add(WanResult(target_id=ids[probe], ok=True))
        db.add(SpeedtestResult(ok=True, device_id=probe))
    assert admin.delete(f"/api/remote-probes/{probe}").status_code == 204
    with session_scope() as db:
        row = db.get(WanTarget, ids[probe])
        assert row.device_id is None and row.enabled is False and row.name == "Bleibt · Lager"
        assert len(row.results) == 1
        q = select(SpeedtestResult).where(SpeedtestResult.device_id.is_not(None))
        assert db.execute(q).first() is None

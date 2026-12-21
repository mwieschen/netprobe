"""Probes: Auswertung, Kopplung über echtes TLS mit Pin und Lauf vom Auftrag bis zum Bericht."""

from __future__ import annotations

import datetime as dt
import threading
import time

import pytest

from app.services import fault_analysis as fa
from app.services import fault_service as fs
from app.services import probe_agent, probe_hub, probe_link
from tests.test_faultfinder import DEAD, case, fake_net, ping, seg, top, wait_done  # noqa: F401 - Fixture

GOOD: dict = {}


def probe(name="EG", kind="lan", gw=None, master=None, refs=None, own=None, pid=1, **kw):
    """Eine Probe, von der aus alles in Ordnung ist, sofern nichts anderes angegeben wird."""
    refs = [{"avg": 15}] * 3 if refs is None else refs
    rows = [("gateway", "gateway", gw or {}), ("master", "master", master or {})]
    rows += [(f"t:{i}", "reference", r) for i, r in enumerate(refs)]
    link = {
        "speed_mbps": 1000,
        "duplex": "full",
        "errors_delta": 0,
        "gateway": "192.168.1.1",
        "addresses": ["192.168.1.60/24"],
        **(own or {}),
    }
    return {
        "id": pid,
        "name": name,
        "kind": kind,
        "location": "",
        "address": "192.168.1.60",
        "error": None,
        "own": link,
        "targets": [{"key": k, "role": r, "name": k, "host": k, "idle": ping(**p)} for k, r, p in rows],
        "dns": [],
        "l2": {},
        **kw,
    }


def site(**kw):
    """Probe an einem anderen Standort hinter dem VPN."""
    own = {"addresses": ["10.9.0.5/24"], "gateway": "10.9.0.1"}
    return probe(name="Filiale", kind="remote", own=own, **{"master": {"avg": 25}, **kw})


def scen(probes, **kw):
    d = case(**kw)
    d["own"]["addresses"] = ["192.168.1.9/24"]
    return {**d, "probes": probes}


BAD_NET = {"gw": {"loss": 8}, "prov": {"loss": 8}, "refs": [{"loss": 9}] * 3}


# --------------------------------------------------------------------------- #
# Auswertung
# --------------------------------------------------------------------------- #


def test_all_points_fine():
    cause, v = top(scen([probe()]))
    assert cause is None and v["level"] == "ok"
    assert any("Messpunkt EG" in x["text"] for x in v["cleared"])


def test_only_the_master_is_affected():
    extra = [("lan", "NAS", "192.168.1.10", {"loss": 9})]
    cause, v = top(scen([probe()], **BAD_NET, extra=extra))
    assert cause == "own_link" and len([s for s in v["suspects"] if s["level"] != "info"]) == 1
    assert seg(v, "router") == seg(v, "line") == seg(v, "internet") == "info"


def test_only_the_probe_is_affected():
    p = probe(gw={"loss": 8}, master={"loss": 9}, refs=[{"loss": 9}] * 3)
    d = scen([p], extra=[("lan", "EG", "192.168.1.60", {"loss": 9}, {"probe_id": 1})])
    cause, v = top(d)
    assert cause == "lan_branch" and "EG" in v["headline"]
    assert "lan_device" not in {s["cause"] for s in v["suspects"]}


def test_probes_confirm_the_shared_line():
    alone = fa.diagnose(case(refs=[{"loss": 9}] * 3, prov={"loss": 9}))["suspects"][0]
    v = fa.diagnose(scen([probe(refs=[{"loss": 9}] * 3)], refs=[{"loss": 9}] * 3, prov={"loss": 9}))
    assert v["suspects"][0]["cause"] == "line" and v["suspects"][0]["score"] > alone["score"]


def test_probe_separates_router_from_switch():
    """Router gestört, Strecke Master ↔ Probe sauber → Router; Strecke auch gestört → gemeinsames LAN."""
    bad = {"gw": {"loss": 9}, "refs": [{"loss": 9}] * 3}
    clean = [("lan", "EG", "192.168.1.60", {}, {"probe_id": 1})]
    assert top(scen([probe(**bad)], **BAD_NET, extra=clean))[0] == "router"
    dirty = [("lan", "EG", "192.168.1.60", {"loss": 9}, {"probe_id": 1})]
    assert top(scen([probe(**bad, master={"loss": 9})], **BAD_NET, extra=dirty))[0] == "lan"


def test_device_reachable_from_probe_is_not_the_device():
    d = scen([probe()], extra=[("lan", "NAS", "192.168.1.10", {}), ("lan", "Drucker", "192.168.1.50", DEAD)])
    tid = d["targets"][-1]["id"]
    assert top(d)[0] == "lan_device"
    d["probes"][0]["targets"].append(
        {"key": f"t:{tid}", "role": "lan", "name": "Drucker", "host": "192.168.1.50", "idle": ping()}
    )
    assert top(d)[0] == "lan"


def test_second_dhcp_server():
    cause, _ = top(scen([probe(own={"gateway": "192.168.1.254"})]))
    assert cause == "lan_dhcp"
    # anderes Netz (VLAN) mit eigenem Router ist normal
    vlan = {"gateway": "192.168.2.1", "addresses": ["192.168.2.60/24"]}
    assert top(scen([probe(own=vlan)]))[0] is None


def test_lan_throughput():
    def tp(a, b=None):
        return {"to_master": a, "from_master": b or a, "retransmits": 0, "error": None}

    assert top(scen([probe(throughput=tp(930))]))[0] is None
    cause, v = top(scen([probe(throughput=tp(94))]))
    assert cause == "lan_branch" and "100 Mbit/s" in v["suspects"][0]["evidence"][0]["text"]
    both = [probe(throughput=tp(94)), probe(name="OG", pid=2, throughput=tp(93))]
    assert top(scen(both))[0] == "own_link"
    # Portgeschwindigkeit unbekannt (WLAN, virtuell): kein Urteil
    assert top(scen([probe(own={"speed_mbps": None}, throughput=tp(94))]))[0] is None


def test_vpn_site():
    dead_tunnel = [("vpn", "Filiale", "10.9.0.5", DEAD, {"probe_id": 1})]
    assert top(scen([site(master=DEAD)], extra=dead_tunnel))[0] == "vpn"
    cause, v = top(scen([site(master=DEAD, refs=[{"loss": 20}] * 3)], extra=dead_tunnel))
    assert cause == "vpn_remote" and "vpn" not in {s["cause"] for s in v["suspects"]}
    # hinter NAT ist die Probe nicht anpingbar: Gegenrichtung zählt
    assert top(scen([site(master={"avg": 25, "loss": 12}, address=None)]))[0] == "vpn"


def test_vpn_throughput_against_both_lines():
    here = {"ok": True, "down": 250, "up": 40}
    there = {"ok": True, "down": 100, "up": 50}

    def run(to_master, from_master, **kw):
        t = {"to_master": to_master, "from_master": from_master, "retransmits": 0, "error": None}
        return top(scen([site(throughput=t, **kw)], speed=here))

    assert run(45, 36, speed=there)[0] is None
    cause, v = run(6, 5, speed=there)
    assert cause == "vpn_slow" and "Filiale" in v["headline"]
    cause, v = run(6, 5)
    assert cause is None and any("nicht bewertbar" in n["text"] for n in v["notes"])


def test_failed_probe_is_listed_as_gap():
    p = {"id": 1, "name": "EG", "kind": "lan", "location": "", "address": None, "error": "keine Rückmeldung"}
    assert any("EG" in g and "keine Rückmeldung" in g for g in fa.diagnose(scen([p]))["gaps"])


# --------------------------------------------------------------------------- #
# Kopplung und Aufträge über TLS
# --------------------------------------------------------------------------- #


def test_code_roundtrip_and_errors():
    pin = "A" * 43 + "="
    code = probe_link.make_code("192.168.1.9:8443", pin, "t" * 32)
    assert probe_link.parse_code(f" {code[:20]}\n{code[20:]} ")["address"] == "192.168.1.9:8443"
    for bad in ("", "NP1-", "NP1-%%%", code[:-9], "XX" + code, probe_link.make_code("-x", pin, "t" * 32)):
        with pytest.raises(ValueError):
            probe_link.parse_code(bad)
    assert probe_link.split_address("https://np.local/") == ("np.local", 443)
    for bad in ("http://np.local", "np.local:99999", "a b", ""):
        with pytest.raises(ValueError):
            probe_link.split_address(bad)


def test_probe_rejects_unsafe_jobs():
    for kind, params in (
        ("measure", {"seconds": 30, "targets": [{"key": "t:1", "host": "-f/etc/passwd"}]}),
        ("measure", {"seconds": 99999}),
        ("throughput", {"port": 5201, "seconds": 9999}),
    ):
        with pytest.raises(ValueError):
            probe_agent.execute(kind, params, "127.0.0.1")
    assert "host" not in probe_link.ThroughputJob.model_fields


def _cert(tmp_path, name):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "np")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    c, k = tmp_path / f"{name}.pem", tmp_path / f"{name}.key"
    c.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    enc = serialization.NoEncryption()
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, enc))
    return c, k


@pytest.fixture
def master(tmp_path, monkeypatch, admin):
    """Probe-Schnittstelle des Masters hinter echtem TLS auf 127.0.0.1 → Adresse."""
    import uvicorn
    from fastapi import FastAPI

    from app.api import remote_probes
    from app.core.config import settings

    cert, key = _cert(tmp_path, "master")
    monkeypatch.setattr(settings, "wachtl_tls_cert", cert)
    app = FastAPI()
    app.include_router(remote_probes.agent_router)
    server = uvicorn.Server(
        uvicorn.Config(app, port=0, ssl_certfile=str(cert), ssl_keyfile=str(key), log_level="error")
    )
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        th.join(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    # Der Hintergrund-Agent der Test-App soll nicht mitfragen, die Tests rufen step() selbst auf.
    probe_agent.agent.shutdown()
    agent = probe_agent.Agent()
    monkeypatch.setattr(probe_agent, "agent", agent)
    yield f"127.0.0.1:{port}"
    agent.shutdown()
    server.should_exit = True
    th.join(5)
    admin.delete("/api/remote-probes/link")
    for p in admin.get("/api/remote-probes").json():
        admin.delete(f"/api/remote-probes/{p['id']}")


def create(admin, address, name="EG", kind="lan"):
    r = admin.post("/api/remote-probes", json={"name": name, "kind": kind, "address": address})
    assert r.status_code == 201, r.text
    return r.json()


def test_join_poll_and_remove(admin, master):
    made = create(admin, master)
    assert made["probe"]["status"] == "pending" and not made["probe"]["online"]
    r = admin.post("/api/remote-probes/link", json={"code": made["code"]})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "EG" and r.json()["master"] == master
    # Code gilt genau einmal, Geheimnisse tauchen nirgends auf
    assert admin.post("/api/remote-probes/link", json={"code": made["code"]}).status_code == 502
    assert "token" not in admin.get("/api/remote-probes/link").text
    assert "hash" not in admin.get("/api/remote-probes").text

    agent = probe_agent.agent
    agent.step()
    assert agent.connected and admin.get("/api/remote-probes").json()[0]["online"]
    admin.delete(f"/api/remote-probes/{made['probe']['id']}")
    agent.step()
    assert not agent.connected and "neu koppeln" in (agent.error or "")


def test_settings_follow_the_master(admin, master, monkeypatch):
    """Vorgabe übernehmen, lokale Änderungen sperren, nach dem Trennen gelten die eigenen Werte."""
    from app.core.config import settings
    from app.workers.scheduler import scheduler_service

    own = {"speedtest_enabled": True, "speedtest_interval_min": 45, "speedtest_server_id": 7}
    assert admin.patch("/api/settings", json=own).status_code == 200
    made = create(admin, master, kind="remote")
    admin.post("/api/remote-probes/link", json={"code": made["code"]})

    # Master und Probe sind hier dieselbe App: der Master gibt abweichende Werte vor.
    wanted = {
        "scheduler_enabled": False,
        "speedtest_enabled": True,
        "speedtest_interval_min": 20,
        "speedtest_server_id": None,
        "report_jitter_warn_ms": 12.5,
        "aus_der_zukunft": 1,
    }
    rev = probe_hub.runtime_settings.revision(wanted)
    monkeypatch.setattr(probe_hub, "settings_for", lambda db, p: {"rev": rev, "values": wanted})
    jitter = settings.report_jitter_warn_ms
    agent = probe_agent.agent
    agent.step()
    assert agent.error is None
    now = admin.get("/api/settings").json()
    assert now["managed_by"] == master and now["speedtest_interval_min"] == 20
    assert now["speedtest_server_id"] is None and settings.report_jitter_warn_ms == 12.5
    assert scheduler_service.scheduler.get_job("speedtest").trigger.interval == dt.timedelta(minutes=20)
    assert scheduler_service.enabled is False

    agent.step()
    assert admin.get("/api/remote-probes").json()[0]["settings_state"] == "current"
    r = admin.patch("/api/settings", json={"speedtest_interval_min": 5})
    assert r.status_code == 409 and master in r.json()["detail"]
    assert admin.post("/api/scheduler/enable").status_code == 409

    # unbrauchbare Vorgabe: bisheriger Stand bleibt, Grund ist sichtbar
    bad = {"rev": "x", "values": {"speedtest_interval_min": -1}}
    monkeypatch.setattr(probe_hub, "settings_for", lambda db, p: bad)
    agent.step()
    assert "speedtest_interval_min" in (agent.error or "") and settings.speedtest_interval_min == 20
    assert admin.get("/api/remote-probes").json()[0]["settings_state"] == "pending"

    admin.delete("/api/remote-probes/link")
    now = admin.get("/api/settings").json()
    assert now["managed_by"] is None and now["speedtest_interval_min"] == 45
    assert now["speedtest_server_id"] == 7
    assert settings.report_jitter_warn_ms == jitter and scheduler_service.enabled is True


def test_settings_for_each_probe(admin, master):
    from app.db.session import session_scope
    from app.models.remote_probe import RemoteProbe

    admin.patch("/api/settings", json={"speedtest_enabled": True, "speedtest_interval_min": 30})
    lan = create(admin, master, name="a", kind="lan")["probe"]
    far = create(admin, master, name="b", kind="remote")["probe"]
    # Vorgabe beim Anlegen: im gleichen Netz misst der Master den Anschluss schon
    assert lan["speedtest_enabled"] is False and far["speedtest_enabled"] is True
    with session_scope() as db:
        site_ = probe_hub.settings_for(db, db.get(RemoteProbe, far["id"]))
    assert site_["values"]["speedtest_enabled"] is True
    admin.patch("/api/settings", json={"speedtest_interval_min": 31})
    with session_scope() as db:
        assert probe_hub.settings_for(db, db.get(RemoteProbe, far["id"]))["rev"] != site_["rev"]


def test_old_probe_gets_no_settings(admin, master, client):
    made = create(admin, master)
    token = probe_link.parse_code(made["code"])["token"]
    token = client.post("/api/remote/v1/enroll", json={"token": token}).json()["token"]
    r = client.post("/api/remote/v1/poll", json={}, headers={"Authorization": f"Bearer {token}"})
    assert "settings" not in r.json()
    assert admin.get("/api/remote-probes").json()[0]["settings_state"] == "unsupported"


def test_wrong_key_gets_no_token(admin, master, tmp_path, monkeypatch):
    """Eine Gegenstelle mit anderem Schlüssel wird abgelehnt, bevor etwas gesendet wird."""
    code = probe_link.parse_code(create(admin, master)["code"])
    other = probe_link.spki_pin_from_pem(_cert(tmp_path, "other")[0].read_text())
    sent = []
    monkeypatch.setattr(probe_link.http.client.HTTPSConnection, "request", lambda *a, **k: sent.append(a))
    with pytest.raises(probe_link.LinkError, match="anderen Schlüssel"):
        probe_link.request(code["address"], other, "/enroll", {"token": code["token"]})
    assert not sent


def test_expired_code_and_foreign_job(admin, master):
    from app.core.timeutils import utcnow
    from app.db.session import session_scope
    from app.models.remote_probe import RemoteProbe

    made = create(admin, master)
    with session_scope() as db:
        db.get(RemoteProbe, made["probe"]["id"]).enroll_expires = utcnow() - dt.timedelta(minutes=1)
    r = admin.post("/api/remote-probes/link", json={"code": made["code"]})
    assert r.status_code == 502 and "abgelaufen" in r.json()["detail"]

    job = probe_hub.hub.submit(1, "speedtest", {})
    assert probe_hub.hub.next_for(2, []) is None
    assert not probe_hub.hub.deliver(2, job.id, {"ok": True}, None)
    # verlorene Antwort: derselbe Auftrag kommt erneut, ein laufender nicht
    assert probe_hub.hub.next_for(1, [])["id"] == probe_hub.hub.next_for(1, [])["id"] == job.id
    assert probe_hub.hub.next_for(1, [job.id]) is None
    assert probe_hub.hub.deliver(1, job.id, {"ok": True, "down": -5}, None)
    with pytest.raises(probe_hub.ProbeError, match="unbrauchbar"):
        probe_hub.hub.wait(job, 1)
    assert probe_hub.hub.next_for(1, []) is None


def test_admin_rules(admin, master, client):
    create(admin, master)
    dup = admin.post("/api/remote-probes", json={"name": "EG", "address": master})
    assert dup.status_code == 409
    assert admin.post("/api/remote-probes", json={"name": "X", "address": "http://a"}).status_code == 400
    assert client.post("/api/remote/v1/poll", json={}).status_code == 401
    client.post("/api/auth/logout")
    assert client.get("/api/remote-probes").status_code == 401
    assert client.post("/api/remote-probes/link", json={"code": "x" * 20}).status_code == 401
    client.post("/api/auth/login", json={"username": "admin", "password": "password123"})


def test_run_with_probe_up_to_report(admin, master, fake_net, monkeypatch):  # noqa: F811
    made = create(admin, master)
    assert admin.post("/api/remote-probes/link", json={"code": made["code"]}).status_code == 200
    agent = probe_agent.agent
    agent.step()
    monkeypatch.setattr(fs, "_PROBE_LEAD_S", 0)
    monkeypatch.setattr(probe_agent.capture_service, "resolve_default_interface", lambda *a: "eth0")
    monkeypatch.setattr(
        probe_agent,
        "throughput",
        lambda job, m: {"to_master": 94.1, "from_master": 93.0, "retransmits": 2, "error": None},
    )
    from contextlib import nullcontext

    monkeypatch.setattr(fs.iperf3_server, "temporary", lambda: nullcontext(5201))
    stop = threading.Event()

    def poll():
        while not stop.is_set():
            agent.step()
            stop.wait(0.05)

    th = threading.Thread(target=poll, daemon=True)
    th.start()
    try:
        req = {"interface": "eth0", "duration_s": 20, "targets": [{"role": "lan", "host": "192.168.1.10"}]}
        run = wait_done(admin, admin.post("/api/faultfinder/runs", json=req).json()["id"])
    finally:
        stop.set()
        th.join(5)
    assert run["status"] == "done", run["error"]
    (p,) = run["results"]["data"]["probes"]
    assert p["error"] is None and p["throughput"]["to_master"] == 94.1
    assert {"gateway", "master", "reference", "lan"} <= {t["role"] for t in p["targets"]}
    causes = {s["cause"]: s for s in run["results"]["verdict"]["suspects"]}
    assert any("Auch von EG aus" in e["text"] for e in causes["line"]["evidence"])
    assert "lan_branch" in causes

    rep = admin.post(f"/api/faultfinder/runs/{run['id']}/report", json={})
    assert rep.status_code == 201, rep.text
    html = admin.get(rep.json()["html_url"]).text
    assert "Messpunkte" in html and "94,1 Mbit/s" in html
    # abgewählt: läuft ohne Probe
    run = wait_done(admin, admin.post("/api/faultfinder/runs", json={**req, "probe_ids": []}).json()["id"])
    assert run["results"]["data"]["probes"] == []


def test_offline_probe_does_not_block_the_run(admin, master, fake_net):  # noqa: F811
    made = create(admin, master)
    admin.post("/api/remote-probes/link", json={"code": made["code"]})
    from app.db.session import session_scope
    from app.models.remote_probe import RemoteProbe

    with session_scope() as db:
        p = db.get(RemoteProbe, made["probe"]["id"])
        p.last_seen = p.last_seen - dt.timedelta(minutes=5)
    req = {"interface": "eth0", "duration_s": 20, "probe_ids": [made["probe"]["id"]]}
    run = wait_done(admin, admin.post("/api/faultfinder/runs", json=req).json()["id"])
    assert run["status"] == "done", run["error"]
    assert any("nicht mit dem Master verbunden" in g for g in run["results"]["verdict"]["gaps"])

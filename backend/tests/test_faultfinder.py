"""Fehlersuche: Fehlerbilder → richtige Ursache, SNMP-Leser, Verlauf und API-Ablauf bis zum Bericht."""

from __future__ import annotations

import socket
import threading
import time
from datetime import timedelta

import pytest

from app.services import fault_analysis as fa
from app.services import fault_service as fs
from app.services import snmp_client as snmp
from app.services.parsers import parse_fping_series, parse_ping_series

TH = {"loss_warn_pct": 1.0, "latency_warn_ms": 100.0, "jitter_warn_ms": 30.0}
DEAD = {"dead": True}


def ping(avg=1.0, loss=0, jitter=0.1, n=300, dead=False):
    if dead:
        return fa.series_stats([None] * n)
    lost = round(n * loss / 100)
    s = fa.series_stats([avg] * (n - lost) + [None] * lost)
    s["jitter"] = jitter
    return s


def case(gw=None, prov=None, refs=None, extra=(), **data):
    """Messdaten eines Laufs; Vorgabe ist ein gesundes Netz mit Vergleichsgerät im LAN."""
    refs = [{"avg": 15}] * 3 if refs is None else refs
    specs = [
        ("gateway", "Router", "192.168.1.1", gw or {}),
        ("provider", "Provider", "62.1.1.1", prov or {"avg": 8}),
    ]
    specs += [("reference", f"Ref{i}", f"9.9.9.{i}", r) for i, r in enumerate(refs)]
    specs += [("lan", "NAS", "192.168.1.10", {})] if not any(e[0] in ("lan", "switch") for e in extra) else []
    targets = [
        {"id": i, "role": role, "name": name, "host": host, "idle": ping(**p)}
        for i, (role, name, host, p) in enumerate(specs)
    ]
    for role, name, host, p, *more in extra:
        targets.append(
            {
                "id": len(targets),
                "role": role,
                "name": name,
                "host": host,
                "idle": ping(**p),
                **(more[0] if more else {}),
            }
        )
    base = {
        "thresholds": TH,
        "own": {
            "iface": "eth0",
            "speed_mbps": 1000,
            "duplex": "full",
            "gateway": "192.168.1.1",
            "errors_delta": 0,
        },
        "targets": targets,
    }
    return {**base, **data}


def top(d):
    v = fa.diagnose(d)
    sus = [s for s in v["suspects"] if s["level"] != "info"]
    return (sus[0]["cause"] if sus else None), v


def seg(v, key):
    return next(s["status"] for s in v["segments"] if s["key"] == key)


# --------------------------------------------------------------------------- #
# Fehlerbilder der aktuellen Messung
# --------------------------------------------------------------------------- #


def test_healthy_network_has_no_suspect():
    cause, v = top(case())
    assert cause is None and v["level"] == "ok" and "Kein Fehler" in v["headline"]
    assert seg(v, "lan") == seg(v, "router") == seg(v, "line") == seg(v, "internet") == "ok"
    assert seg(v, "vpn") == "nodata"  # nicht geprüft ist nicht dasselbe wie in Ordnung
    assert any("VPN" in g for g in v["gaps"])


def test_single_lost_packet_is_not_a_fault():
    assert top(case(gw={"loss": 100 / 300}))[0] is None


def test_router_ping_deprioritised_is_exonerated():
    cause, v = top(case(gw={"loss": 20, "avg": 35, "jitter": 20}))
    assert cause is None and any("nachrangig" in n["text"] for n in v["notes"])


def test_router_blocking_ping_is_not_a_fault():
    assert top(case(gw=DEAD))[0] is None


def test_router_fault_when_lan_is_fine():
    cause, v = top(case(gw={"loss": 8}, prov={"loss": 8, "avg": 8}, refs=[{"loss": 9, "avg": 15}] * 3))
    assert cause == "router" and v["level"] == "fail"
    assert seg(v, "internet") == "info"  # Folge, kein eigener Verdacht


def test_lan_fault_when_everything_local_is_bad():
    cause, v = top(
        case(
            gw={"loss": 8},
            prov={"loss": 8},
            refs=[{"loss": 9}] * 3,
            extra=[
                ("lan", "NAS", "192.168.1.10", {"loss": 7}),
                ("switch", "SW1", "192.168.1.2", {"loss": 7}),
            ],
        )
    )
    assert cause == "lan" and seg(v, "lan") == "fail" and seg(v, "router") == "info"


def test_without_lan_comparison_both_remain_possible():
    d = case(gw={"loss": 8}, prov={"loss": 8}, refs=[{"loss": 9}] * 3)
    d["targets"] = [t for t in d["targets"] if t["role"] != "lan"]
    _, v = top(d)
    assert {s["cause"] for s in v["suspects"]} >= {"router", "lan"}
    assert any("Vergleichsgerät" in g for g in v["gaps"])


def test_internet_down_router_ok_is_the_line():
    cause, v = top(case(prov=DEAD, refs=[DEAD] * 3))
    assert cause == "line" and v["suspects"][0]["confidence"] == "sehr wahrscheinlich"


def test_loss_behind_provider_node_is_the_internet():
    assert top(case(refs=[{"loss": 10, "avg": 15}] * 3))[0] == "internet"


def test_loss_from_provider_node_on_is_the_line():
    assert top(case(prov={"loss": 9, "avg": 8}, refs=[{"loss": 10, "avg": 15}] * 3))[0] == "line"


def test_icmp_blocked_reference_with_open_port_is_reachable():
    d = case(refs=[DEAD] * 3, prov=DEAD)
    for t in d["targets"]:
        if t["role"] == "reference":
            t.update(tcp={"ok": 5, "failed": 0, "avg_ms": 12}, port=443)
    cause, v = top(d)
    assert cause is None and seg(v, "internet") == "ok"


def test_vpn_tunnel_vs_remote_side_vs_consequence():
    vpn = ("vpn", "Server Zentrale", "10.9.0.5", DEAD)
    assert top(case(extra=[vpn, ("vpn_peer", "Zentrale", "80.1.1.1", {"avg": 20})]))[0] == "vpn"
    assert top(case(extra=[vpn, ("vpn_peer", "Zentrale", "80.1.1.1", {"loss": 30})]))[0] == "vpn_remote"
    cause, v = top(case(prov=DEAD, refs=[DEAD] * 3, extra=[vpn]))
    assert cause == "line" and seg(v, "vpn") == "info"


def test_vpn_mtu():
    mtu = {"mtu": {"ok": False, "path_mtu": None}}
    assert top(case(extra=[("vpn", "Server", "10.9.0.5", {"avg": 20}, mtu)]))[0] == "vpn_mtu"


def test_service_port_closed():
    tcp = {"tcp": {"ok": 0, "failed": 5, "avg_ms": None}, "port": 5061, "scope": "public"}
    assert top(case(extra=[("service", "3CX", "80.1.1.9", {"avg": 20}, tcp)]))[0] == "service"


def test_single_lan_device_is_named():
    cause, v = top(
        case(
            extra=[
                ("lan", "NAS", "192.168.1.10", {}),
                ("lan", "Telefon Empfang", "192.168.1.50", {"loss": 12}),
            ]
        )
    )
    assert cause == "lan_device" and "Telefon Empfang" in v["headline"]


def test_layer2_and_own_link():
    assert top(case(l2={"broadcast_pps": 4000}))[0] == "lan_loop"
    dup = [{"ip": "192.168.1.1", "macs": ["aa", "bb"]}]
    cause, v = top(case(l2={"broadcast_pps": 5, "duplicate_ips": dup}))
    assert cause == "lan_ip" and "Router!" in v["suspects"][0]["evidence"][0]["text"]
    d = case()
    d["own"]["duplex"] = "half"
    assert top(d)[0] == "own_link"


def test_switch_port_errors_name_the_port():
    port = {
        "name": "Gi0/7",
        "alias": "Uplink",
        "up": True,
        "duplex": "full",
        "errors_delta": 42,
        "discards_delta": 0,
    }
    cause, v = top(case(switches=[{"name": "SW1", "host": "192.168.1.2", "ports": [port]}]))
    assert cause == "lan_port" and "Gi0/7" in v["headline"]


def test_dns_fault_only_when_public_servers_answer():
    bad = {"server": "192.168.1.1", "public": False, "n": 4, "failed": 4, "avg_ms": None}
    good = {"server": "1.1.1.1", "public": True, "n": 4, "failed": 0, "avg_ms": 12}
    assert top(case(dns=[bad, good]))[0] == "dns"
    cause, v = top(case(prov=DEAD, refs=[DEAD] * 3, dns=[bad, {**good, "failed": 4}]))
    assert cause == "line" and seg(v, "dns") == "info"


def _loaded(gw_ms, ref_ms, **kw):
    d = case(**kw)
    for t in d["targets"]:
        if t["role"] == "gateway":
            t["load"] = ping(avg=gw_ms)
        elif t["role"] == "reference":
            t["load"] = ping(avg=ref_ms)
    return d


def test_latency_under_load():
    assert top(_loaded(1.5, 315))[0] == "line_load"
    assert top(_loaded(200, 315))[0] == "router"
    assert top(_loaded(1.5, 30))[0] is None


def test_low_bandwidth_line_vs_own_port():
    d = case(speed={"ok": True, "down": 90, "up": 40}, expected={"down": 250, "up": 40})
    assert top(d)[0] == "line_speed"
    d["own"]["speed_mbps"] = 100
    cause, v = top(d)
    assert cause == "own_link" and "line_speed" not in {s["cause"] for s in v["suspects"]}


def test_evidence_accumulates():
    one = case(l2={"broadcast_pps": 300})
    both = case(l2={"broadcast_pps": 300, "stp_changes": 4})
    assert fa.diagnose(both)["suspects"][0]["score"] > fa.diagnose(one)["suspects"][0]["score"]


def test_no_measurement_is_not_reported_as_healthy():
    v = fa.diagnose({"thresholds": TH, "targets": [], "own": {}})
    assert v["level"] == "warn" and "Keine Messwerte" in v["headline"]


# --------------------------------------------------------------------------- #
# Verlauf
# --------------------------------------------------------------------------- #


def src(name, segment, *outages, **kw):
    return {"name": name, "segment": segment, "outages": [list(o) for o in outages], **kw}


def test_outages_are_attributed_to_their_origin():
    def causes(*sources):
        return [e["cause"] for e in fa.attribute_outages(list(sources))]

    a, b = (1000, 1200), (1010, 1190)
    assert causes(src("gw", "router"), src("r1", "internet", a), src("r2", "internet", b)) == ["line"]
    assert causes(src("r1", "internet", a), src("r2", "internet")) == ["internet"]
    assert causes(src("gw", "router", a), src("r1", "internet", b), src("nas", "lan")) == ["router"]
    # Router pingt nicht, Internet lief weiter: kein Ausfall
    assert causes(src("gw", "router", a), src("r1", "internet")) == []
    # VPN fällt mit dem Internet aus: eine Störung, Ursprung Anschluss
    assert causes(src("r1", "internet", a), src("vpn", "vpn", b)) == ["line"]
    assert causes(src("r1", "internet"), src("vpn", "vpn", b)) == ["vpn"]
    # PC über Nacht aus erklärt den Internetausfall nicht
    assert sorted(
        causes(src("pc", "lan", (0, 40000)), src("r1", "internet", a), src("r2", "internet", b))
    ) == [
        "lan_device",
        "line",
    ]
    assert causes(src("tot", "router", (0, 9999), always_down=True)) == []


def test_history_only_fault_is_marked_as_such():
    outs = [
        {"cause": "line", "from": i * 1000, "until": i * 1000 + 300, "names": ["Google"]} for i in range(4)
    ]
    _, v = top(case(history={"items": [], "outages": outs}))
    assert v["suspects"][0]["cause"] == "line" and not v["suspects"][0]["current"]
    assert "aktuell unauffällig" in v["headline"]


def test_current_fault_outranks_old_history():
    old = {"segment": "internet", "severity": "critical", "text": "", "device": False, "independent": False}
    h = {
        "items": [{**old, "label": f"Ziel {i}"} for i in range(9)],
        "outages": [
            {"cause": "internet", "from": i * 999, "until": i * 999 + 900, "names": ["x"]} for i in range(9)
        ],
    }
    cause, v = top(case(prov=DEAD, refs=[DEAD] * 3, history=h))
    assert cause == "line" and "internet" in {s["cause"] for s in v["suspects"]}


def test_unreachable_single_target_in_history_is_weak():
    base = {"segment": "internet", "text": "", "device": False, "independent": False}
    items = [
        {**base, "severity": "critical", "label": "falsch eingetragen", "always_down": True},
        {**base, "severity": "ok", "label": "Google", "always_down": False},
    ]
    assert fa.diagnose(case(history={"items": items, "outages": []}))["level"] == "ok"


def test_powered_off_pc_raises_no_alarm():
    items = [
        {
            "segment": "lan",
            "severity": "critical",
            "label": "PC",
            "text": "",
            "device": True,
            "independent": False,
        }
    ]
    outs = [{"cause": "lan_device", "from": 0, "until": 40000, "names": ["PC"]}]
    v = fa.diagnose(case(history={"items": items, "outages": outs}))
    assert v["level"] != "fail"


# --------------------------------------------------------------------------- #
# Parser und Umgebung
# --------------------------------------------------------------------------- #


def test_series_parsers_keep_position_of_lost_packets():
    assert parse_fping_series("1.1.1.1 : 12.3 - 10.1\n", 4) == [12.3, None, 10.1, None]
    assert parse_fping_series("foo: Name or service not known\n", 2) == [None, None]
    line = "64 bytes from 1.1.1.1: icmp_seq={} ttl=59 time={} ms\n"
    out = line.format(1, 12.3) + line.format(3, 9)
    assert parse_ping_series(out, 3) == [12.3, None, 9.0]


def test_path_info():
    def hops(*ips):
        return [{"ip": ip} for ip in ips]

    assert fs.path_info(hops("192.168.1.1", "62.1.1.1", "1.1.1.1"), "1.1.1.1") == {
        "private_hops": 1,
        "provider": "62.1.1.1",
        "cgnat": False,
    }
    assert fs.path_info(hops("192.168.1.1", "10.0.0.1", None, "100.64.0.1"), "1.1.1.1") == {
        "private_hops": 2,
        "provider": "100.64.0.1",
        "cgnat": True,
    }
    assert fs.path_info(hops("192.168.1.1", "1.1.1.1"), "1.1.1.1")["provider"] is None


def test_summarize_layer2():
    ff = "ff:ff:ff:ff:ff:ff"
    rows = [
        ["1.0", ff, "192.168.1.5", "AA:AA", ""],
        ["2.0", ff, "192.168.1.5", "bb:bb", ""],
        ["3.0", ff, "0.0.0.0", "cc:cc", ""],
        ["4.0", "01:80:c2:00:00:00", "", "", "1"],
        ["6.0", "01:80:c2:00:00:00", "", "", "True"],
        ["40.0", "01:80:c2:00:00:00", "", "", "1"],
    ]
    out = fs.summarize_layer2(rows, 60)
    assert out["broadcast_pps"] == 0.05 and out["stp_changes"] == 2
    assert out["duplicate_ips"] == [{"ip": "192.168.1.5", "macs": ["aa:aa", "bb:bb"]}]


# --------------------------------------------------------------------------- #
# SNMP gegen einen simulierten Switch
# --------------------------------------------------------------------------- #


@pytest.fixture
def fake_switch():
    """GETBULK-Agent mit zwei Ethernet-Ports und einem VLAN-Interface."""
    c = snmp._COLUMNS
    table: dict[tuple[int, ...], bytes] = {}

    def put(col, idx, val):
        body = snmp._tlv(0x04, val.encode()) if isinstance(val, str) else snmp._int(val)
        table[tuple(int(x) for x in f"{c[col]}.{idx}".split("."))] = body

    for idx, typ in ((1, 6), (2, 6), (300, 53)):
        put("type", idx, typ)
        put("name", idx, f"Gi0/{idx}")
        put("oper", idx, 1 if idx != 2 else 2)
        put("speed", idx, 1000)
        put("in_errors", idx, 5 * idx)
    put("duplex", 1, 2)
    big = tuple(int(x) for x in f"{c['out_errors']}.1".split("."))
    table[big] = snmp._tlv(0x46, (2**40).to_bytes(6, "big"))
    order = sorted(table)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(0.2)
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            try:
                data, addr = sock.recvfrom(4096)
            except (TimeoutError, ConnectionResetError):
                continue
            _, msg, _ = snmp._read(data, 0)
            _, _, p = snmp._read(msg, 0)
            _, community, p = snmp._read(msg, p)
            if community != b"lesen":
                continue
            _, pdu, _ = snmp._read(msg, p)
            _, rid, p = snmp._read(pdu, 0)
            _, _, p = snmp._read(pdu, p)
            _, _, p = snmp._read(pdu, p)
            _, binds, _ = snmp._read(pdu, p)
            _, vb, _ = snmp._read(binds, 0)
            _, oid, _ = snmp._read(vb, 0)
            start = tuple(int(x) for x in snmp._decode_oid(oid).split("."))
            hits = [o for o in order if o > start][:2]
            body = b"".join(
                snmp._tlv(0x30, snmp._oid(".".join(map(str, o))) + table[o]) for o in hits
            ) or snmp._tlv(0x30, snmp._oid("1.3.9") + b"\x82\x00")
            resp = snmp._tlv(0xA2, snmp._tlv(0x02, rid) + snmp._int(0) + snmp._int(0) + snmp._tlv(0x30, body))
            sock.sendto(snmp._tlv(0x30, snmp._int(1) + snmp._tlv(0x04, community) + resp), addr)

    th = threading.Thread(target=serve, daemon=True)
    th.start()
    yield sock.getsockname()[1]
    stop.set()
    th.join()
    sock.close()


def test_snmp_reads_ethernet_ports_only(fake_switch):
    ports = snmp.read_ports("127.0.0.1", "lesen", fake_switch)
    assert set(ports) == {1, 2}
    assert ports[1]["name"] == "Gi0/1" and ports[1]["duplex"] == "half" and ports[1]["up"]
    assert ports[1]["errors"] == 5 + 2**40 and ports[1]["speed_mbps"] == 1000
    assert not ports[2]["up"] and ports[2]["duplex"] is None


def test_snmp_wrong_community_reports_error(fake_switch, monkeypatch):
    monkeypatch.setattr(snmp, "TIMEOUT_S", 0.1)
    with pytest.raises(snmp.SnmpError):
        snmp.read_ports("127.0.0.1", "falsch", fake_switch)


def test_snmp_compare_handles_counter_reset():
    p = {
        "name": "1",
        "alias": "",
        "up": True,
        "speed_mbps": 1000,
        "duplex": "full",
        "errors": 9,
        "discards": 0,
    }
    assert snmp.compare_ports({1: p}, {1: {**p, "errors": 12}})[0]["errors_delta"] == 3
    assert snmp.compare_ports({1: p}, {1: {**p, "errors": 0}})[0]["errors_delta"] == 0


def test_oid_roundtrip():
    oid = "1.3.6.1.2.1.31.1.1.1.15.10101"
    assert snmp._decode_oid(snmp._read(snmp._oid(oid), 0)[1]) == oid


# --------------------------------------------------------------------------- #
# Kompletter Lauf über die API (Messprogramme ersetzt)
# --------------------------------------------------------------------------- #


@pytest.fixture
def fake_net(monkeypatch):
    """Router in Ordnung, Internet ab Provider mit 20 % Verlust."""

    def series(host, seconds):
        n = 100
        if host.startswith("192.168."):
            return [0.5] * n, 0.2, None
        return [None if i % 5 == 0 else 20.0 for i in range(n)], 0.2, None

    monkeypatch.setattr(fs, "ping_series", series)
    monkeypatch.setattr(
        fs,
        "environment",
        lambda i: {
            "iface": i,
            "speed_mbps": 1000,
            "duplex": "full",
            "addresses": ["192.168.1.9/24"],
            "gateway": "192.168.1.1",
        },
    )
    hops = [
        {"hop": 1, "ip": "192.168.1.1", "host": None, "count": 10, "loss": 0, "rtt_avg": 0.5, "net": ""},
        {
            "hop": 2,
            "ip": "62.1.1.1",
            "host": "<b>evil</b>",
            "count": 10,
            "loss": 2,
            "rtt_avg": 9.0,
            "net": "AS1",
        },
    ]
    monkeypatch.setattr(
        fs,
        "trace",
        lambda h: {
            "target": h,
            "reached": True,
            "error": None,
            "hops": fs.wachtl_results.evaluate_hops(hops),
        },
    )
    monkeypatch.setattr(fs, "tcp_probe", lambda *a: {"ok": 5, "failed": 0, "avg_ms": 20.0, "error": None})
    monkeypatch.setattr(fs, "dns_servers", lambda: ["192.168.1.1"])
    monkeypatch.setattr(
        fs,
        "dns_probe",
        lambda s: {
            "server": s,
            "public": s in fs.PUBLIC_DNS,
            "n": 4,
            "failed": 0,
            "avg_ms": 9.0,
            "error": None,
        },
    )
    monkeypatch.setattr(
        fs, "layer2_probe", lambda i, s: {"broadcast_pps": 3.0, "stp_changes": 0, "duplicate_ips": []}
    )
    monkeypatch.setattr(fs, "_mtu", lambda h: {"ok": True, "path_mtu": 1492, "error": None})
    monkeypatch.setattr(fs, "_snmp", lambda t: {})
    monkeypatch.setattr(fs, "_LOAD_PING_S", 0)
    monkeypatch.setattr(
        fs,
        "_speedtest",
        lambda: {"ok": True, "down": 95.0, "up": 38.0, "ping": 12.0, "server": "X", "error": None},
    )
    monkeypatch.setattr(fs.time, "sleep", lambda s: None)


REQUEST = {
    "interface": "eth0",
    "duration_s": 20,
    "expected_down": 100,
    "targets": [
        {"role": "switch", "name": "SW1", "host": "192.168.1.2", "community": "geheim"},
        {"role": "vpn", "name": "Zentrale", "host": "10.9.0.5"},
    ],
}


def wait_done(admin, run_id):
    done = threading.Event()
    for _ in range(200):
        run = admin.get(f"/api/faultfinder/runs/{run_id}").json()
        if run["status"] != "running":
            return run
        done.wait(0.05)
    raise AssertionError("Lauf nicht fertig")


def test_run_report_monitor(admin, fake_net, monkeypatch):
    r = admin.post("/api/faultfinder/runs", json=REQUEST)
    assert r.status_code == 202, r.text
    run = wait_done(admin, r.json()["id"])
    assert run["status"] == "done", run["error"]
    verdict = run["results"]["verdict"]
    assert verdict["suspects"][0]["cause"] == "line" and run["level"] == "fail"
    assert "series" not in run["results"]["data"]["targets"][0]["idle"]

    # SNMP-Community taucht nirgends wieder auf
    assert "geheim" not in admin.get(f"/api/faultfinder/runs/{run['id']}").text
    cfg = admin.get("/api/faultfinder/config")
    assert "geheim" not in cfg.text and cfg.json()["targets"][0]["name"] == "SW1"

    r = admin.post(
        f"/api/faultfinder/runs/{run['id']}/report",
        json={"customer": "<script>x</script>", "location": "Halle", "conclusion": "Provider informieren"},
    )
    assert r.status_code == 201, r.text
    rep = r.json()
    assert rep["kind"] == "fault" and rep["report_no"] and rep["verdict"]["level"] == "fail"
    html = admin.get(rep["html_url"]).text
    assert "<script>" not in html and "<b>evil</b>" not in html and "geheim" not in html
    for text in (
        "Internetanschluss / Provider",
        "Provider informieren",
        "Messwerte je Abschnitt",
        rep["sha256"],
    ):
        assert text in html
    assert html.count("<svg") == 2
    assert admin.get(f"/api/reports/{rep['id']}/verify").json()["ok"] is True

    started: list[str] = []
    monkeypatch.setattr("app.api.faultfinder.ping_manager.start", lambda job: started.append(job.host))
    r = admin.post(f"/api/faultfinder/runs/{run['id']}/monitor").json()
    assert r["started"] == len(started) and "192.168.1.1" in started and "1.1.1.1" in started
    again = admin.post(f"/api/faultfinder/runs/{run['id']}/monitor").json()
    assert again == {"started": 0, "already_running": r["started"]}

    assert admin.delete(f"/api/faultfinder/runs/{run['id']}").status_code == 204


def test_history_is_collected_from_stored_tests(admin):
    from app.core.timeutils import utcnow
    from app.db.session import session_scope
    from app.models.speedtest import SpeedtestResult
    from app.models.wan import WanResult, WanTarget

    now = utcnow() - timedelta(days=40)  # Zeitraum ohne Daten anderer Tests
    with session_scope() as db:
        ids = []
        for name, host in (("T-Router", "192.168.77.1"), ("T-Ref", "9.9.9.9"), ("T-Büro", "10.44.0.5")):
            t = WanTarget(name=name, host=host, enabled=False)
            db.add(t)
            db.flush()
            ids.append(t.id)
        for i in range(60):
            ts = now - timedelta(minutes=60 - i)
            down = 20 <= i < 30
            for tid, ok in zip(ids, (True, not down, not down), strict=True):
                db.add(
                    WanResult(
                        target_id=tid,
                        ts=ts,
                        ok=ok,
                        loss_pct=0 if ok else 100,
                        rtt_avg=(1 if tid == ids[0] else 26) if ok else None,
                    )
                )
        db.add(SpeedtestResult(ts=now - timedelta(minutes=5), ok=True, download_mbps=20, upload_mbps=10))
    with session_scope() as db:
        nets = fs._nets({"addresses": ["192.168.77.9/24"]})
        h = fs.collect_history(
            db,
            now - timedelta(hours=2),
            now,
            {"192.168.77.1": "gateway", "9.9.9.9": "reference"},
            nets,
            {"down": 100},
        )
    by_name = {i["name"]: i for i in h["items"]}
    assert by_name["T-Router"]["segment"] == "router" and by_name["T-Router"]["severity"] == "ok"
    assert by_name["T-Büro"]["segment"] == "vpn"
    # Der Ausfall ist dem Anschluss zugeordnet und zählt nicht zusätzlich als Paketverlust des VPN
    assert by_name["T-Büro"]["severity"] == "ok" and by_name["T-Büro"]["outages"] == 1
    assert by_name["Internetanschluss"]["severity"] == "critical"
    hits = [o for o in h["outages"] if "T-Ref" in o["names"]]
    assert len(hits) == 1 and hits[0]["cause"] in ("line", "internet") and "T-Büro" in hits[0]["names"]


def test_api_rejects_bad_input_and_parallel_runs(admin, client):
    bad = {"duration_s": 20, "targets": [{"role": "lan", "host": "-oProxy=x"}]}
    assert admin.post("/api/faultfinder/runs", json=bad).status_code == 400
    assert admin.post("/api/faultfinder/runs", json={"interface": "a;b", "duration_s": 20}).status_code == 400
    bad["targets"] = [{"role": "gateway", "host": "1.1.1.1"}]
    assert admin.post("/api/faultfinder/runs", json=bad).status_code == 422
    assert fs._run_lock.acquire(timeout=5)
    try:
        assert admin.post("/api/faultfinder/runs", json={"duration_s": 20}).status_code == 409
    finally:
        fs._run_lock.release()


def test_requires_login(client):
    assert client.post("/api/faultfinder/runs", json={}).status_code == 401


def test_failed_run_is_reported_and_lock_released(admin, fake_net, monkeypatch):
    def boom(i):
        raise RuntimeError("kaputt")

    monkeypatch.setattr(fs, "environment", boom)
    run = wait_done(admin, admin.post("/api/faultfinder/runs", json=REQUEST).json()["id"])
    assert run["status"] == "error" and "kaputt" in run["error"]
    deadline = time.monotonic() + 5
    while fs._run_lock.locked() and time.monotonic() < deadline:
        pass
    assert not fs._run_lock.locked()


def test_restart_closes_interrupted_runs():
    from app.db.session import session_scope
    from app.models.fault import FaultRun

    with session_scope() as db:
        row = FaultRun(status="running")
        db.add(row)
        db.flush()
        rid = row.id
    fs.close_interrupted()
    with session_scope() as db:
        assert db.get(FaultRun, rid).status == "error"

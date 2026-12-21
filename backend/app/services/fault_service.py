"""Fehlersuche: misst alle Abschnitte des Netzwegs gleichzeitig und bezieht gespeicherte Tests ein.

Ablauf eines Laufs (:func:`run`, im Hintergrund-Thread):

1. **Umgebung** – Schnittstelle, Router, DNS-Server, Netzwerkpfad (Provider-Knoten), Switch-Zähler.
2. **Messung ohne Last** – alle Ziele werden gleichzeitig alle 200 ms angepingt, parallel TCP-Ports,
   DNS und ein Mitschnitt der Broadcasts/Multicasts. Nur zeitgleiche Werte sind vergleichbar.
3. **Paketgröße** – Pfad-MTU ins Internet und ins VPN.
4. **Messung unter Last** – Speedtest, dabei Pings zu Router, Provider und Internet.
5. **Verlauf** – gespeicherte Ergebnisse aller anderen Tests im gewählten Zeitraum.
6. **Auswertung** – ``fault_analysis.diagnose``.

Jeder Teil darf scheitern (fehlendes Programm, keine Rechte): Er steht dann unter „nicht geprüft“,
der Lauf geht weiter. SNMP-Communitys werden weder gespeichert noch geloggt.
"""

from __future__ import annotations

import ipaddress
import json
import re
import shutil
import socket
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import __version__
from app.core.config import settings
from app.core.logging import get_logger
from app.core.timeutils import utcnow
from app.db.session import session_scope
from app.models.fault import FaultRun
from app.models.mtu import MtuTest
from app.models.ping import PingJob
from app.models.remote_probe import RemoteProbe
from app.models.wachtl import WachtlCheck, WachtlProbe
from app.services import (
    capture_service,
    customer_report,
    fault_analysis,
    kvstore,
    mtu_service,
    probe_hub,
    probe_link,
    snmp_client,
    speedtest_service,
    traceroute_service,
    wachtl_results,
    wachtl_service,
    wan_service,
)
from app.services.health import run_check
from app.services.iperf_service import iperf3_server
from app.services.parsers import parse_fping_series, parse_ping_series
from app.services.proc import ToolNotFoundError, run_sync, validate_network_target
from app.services.report_spec import (
    TYPES,
    auto_profile,
    compute_stats,
    detect_outages,
    evaluate,
    fmt,
    fmt_duration,
    profile_thresholds,
)

log = get_logger("netprobe.fault")

CONFIG_KEY = "fault_config"
REFERENCES = (("Cloudflare", "1.1.1.1"), ("Google", "8.8.8.8"), ("Quad9", "9.9.9.9"))
PUBLIC_DNS = ("1.1.1.1", "8.8.8.8")
_DNS_NAMES = ("www.google.com", "www.microsoft.com", "www.cloudflare.com", "www.heise.de")
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_PING_PERIOD_S = 0.2  # fping -p 200 (wan_service.build_fping_args)
_LOAD_PING_S = 20
_PROBE_LEAD_S = 8  # jede Probe fragt alle 3 s nach Aufträgen
_CAPTURE_MAX_PACKETS = 300_000
_SYS_NET = Path("/sys/class/net")
MAX_HISTORY_SOURCES = 80

_run_lock = threading.Lock()


class FaultBusy(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# Umgebung
# --------------------------------------------------------------------------- #


def _ip_json(*args: str) -> list[dict]:
    try:
        proc = run_sync([settings.ip_bin, "-j", *args], timeout=10)
        data = json.loads(proc.stdout or "[]")
    except (ToolNotFoundError, OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def _sys(iface: str, name: str) -> str | None:
    try:
        return (_SYS_NET / iface / name).read_text().strip()
    except OSError:  # z. B. "speed" bei virtuellen Schnittstellen
        return None


def _sys_int(iface: str, name: str) -> int | None:
    v = _sys(iface, name)
    return int(v) if v and v.lstrip("-").isdigit() else None


def link_counters(iface: str) -> dict:
    errs = [_sys_int(iface, f"statistics/{k}") for k in ("rx_errors", "tx_errors", "collisions")]
    known = [e for e in errs if e is not None]
    return {"errors": sum(known) if known else None, "carrier": _sys_int(iface, "carrier_changes")}


def apply_link_delta(own: dict, before: dict, after: dict) -> None:
    """Fehler und Verbindungsabrisse während der Messung in ``own`` eintragen."""
    own["errors_total"] = after["errors"]
    if before["errors"] is not None and after["errors"] is not None:
        own["errors_delta"] = max(0, after["errors"] - before["errors"])
    if before["carrier"] is not None and after["carrier"] is not None:
        own["carrier_delta"] = max(0, after["carrier"] - before["carrier"])


def environment(iface: str) -> dict:
    """Eigene Schnittstelle, Adressen und Router."""
    speed = _sys_int(iface, "speed")
    addrs = [
        f"{a['local']}/{a['prefixlen']}"
        for link in _ip_json("-4", "addr", "show", "dev", iface)
        for a in link.get("addr_info", [])
        if a.get("local") and a.get("prefixlen") is not None
    ]
    gateway = None
    for route in _ip_json("-4", "route", "show", "default"):
        if route.get("gateway") and (route.get("dev") == iface or gateway is None):
            gateway = route["gateway"]
            if route.get("dev") == iface:
                break
    duplex = _sys(iface, "duplex")
    return {
        "iface": iface,
        "speed_mbps": speed if speed and speed > 0 else None,
        "duplex": duplex if duplex in ("half", "full") else None,
        "addresses": addrs,
        "gateway": gateway,
    }


def dns_servers() -> list[str]:
    """Vom System benutzte DNS-Server (bei systemd-resolved die echten statt 127.0.0.53)."""
    for path in (Path("/run/systemd/resolve/resolv.conf"), Path("/etc/resolv.conf")):
        try:
            text = path.read_text()
        except OSError:
            continue
        out = [m for m in re.findall(r"^\s*nameserver\s+(\S+)", text, re.M) if ":" not in m]
        if out:
            return out[:3]
    return []


def _nets(own: dict) -> list:
    return [ipaddress.ip_interface(a).network for a in own.get("addresses") or []]


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _resolve(host: str) -> str | None:
    try:
        return socket.gethostbyname(host)
    except OSError:
        return None


def scope_of(ip: str | None, nets: list) -> str:
    """``lan`` (eigenes Netz), ``private`` (anderes privates Netz) oder ``public``."""
    if not ip or not _is_ip(ip):
        return "public"
    addr = ipaddress.ip_address(ip)
    if any(addr in n for n in nets if n.version == addr.version):
        return "lan"
    return "private" if auto_profile(ip) == "lan" else "public"


# --------------------------------------------------------------------------- #
# Einzelmessungen
# --------------------------------------------------------------------------- #


def ping_series(host: str, seconds: int) -> tuple[list[float | None], float, str | None]:
    """→ (Laufzeiten in ms bzw. ``None``, Abstand in s, Fehler)."""
    host = validate_network_target(host)
    try:
        if shutil.which(settings.fping_bin):
            period, count = _PING_PERIOD_S, max(5, int(seconds / _PING_PERIOD_S))
            proc = run_sync(wan_service.build_fping_args(host, count, 1000), timeout=seconds + 15)
            series = parse_fping_series(proc.stderr, count)
        else:
            period, count = 1.0, max(5, seconds)
            proc = run_sync(wan_service.build_ping_args(host, count, 1000), timeout=count * 2 + 10)
            series = parse_ping_series(proc.stdout, count)
    except ToolNotFoundError as exc:
        return [], 1.0, str(exc)
    if proc.returncode not in (0, 1) and not any(x is not None for x in series):
        return [], period, (proc.stderr.strip().splitlines() or [f"Exit-Code {proc.returncode}"])[-1][:200]
    return series, period, None


def tcp_probe(host: str, port: int, attempts: int, pause_s: float) -> dict:
    ok, failed, error = 0, 0, None
    times: list[float] = []
    for i in range(attempts):
        if i:
            time.sleep(pause_s)
        t0 = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=3):
                ok += 1
                times.append((time.perf_counter() - t0) * 1000)
        except OSError as exc:
            failed += 1
            error = str(exc)[:200]
    return {
        "ok": ok,
        "failed": failed,
        "avg_ms": round(sum(times) / len(times), 1) if times else None,
        "error": error,
    }


def dns_probe(server: str) -> dict:
    failed, error = 0, None
    times: list[float] = []
    for name in _DNS_NAMES:
        res = run_check("dns", name, {"servers": [server]})
        if res.ok and res.response_ms is not None:
            times.append(res.response_ms)
        else:
            failed += 1
            error = (res.error or res.status or "")[:200]
    return {
        "server": server,
        "public": server in PUBLIC_DNS,
        "n": len(_DNS_NAMES),
        "failed": failed,
        "avg_ms": round(sum(times) / len(times), 1) if times else None,
        "error": error,
    }


def _tshark_fields(path: Path, dfilter: str | None, *fields: str) -> list[list[str]]:
    args = [settings.tshark_bin, "-n", "-r", str(path)]
    if dfilter:
        args += ["-Y", dfilter]
    args += ["-T", "fields", "-E", "occurrence=f", "-E", "separator=/t"]
    for f in fields:
        args += ["-e", f]
    out = run_sync(args, timeout=settings.tshark_timeout_s).stdout
    return [(line.split("\t") + [""] * len(fields))[: len(fields)] for line in out.splitlines() if line]


def summarize_layer2(rows: list[list[str]], seconds: float) -> dict:
    """Rein. Zeilen: Zeit, Ziel-MAC, ARP-Absender-IP, ARP-Absender-MAC, STP-TC-Flag."""
    bcast = mcast = tc_events = 0
    macs: dict[str, set[str]] = defaultdict(set)
    last_tc: float | None = None
    times: list[float] = []
    for ts, dst, arp_ip, arp_mac, tc in rows:
        try:
            t = float(ts)
        except ValueError:
            continue
        times.append(t)
        if dst.lower() == "ff:ff:ff:ff:ff:ff":
            bcast += 1
        else:
            mcast += 1
        if arp_ip and arp_ip != "0.0.0.0" and arp_mac:  # noqa: S104 - ARP-Probe, keine Bindung
            macs[arp_ip].add(arp_mac.lower())
        if tc.lower() in ("1", "true"):
            # Das TC-Flag bleibt über viele BPDUs gesetzt; erst nach einer Pause zählt es neu.
            if last_tc is None or t - last_tc > 10:
                tc_events += 1
            last_tc = t
    # Bei einem Sturm endet der Mitschnitt vorzeitig am Paketlimit: dann zählt die echte Dauer.
    span = max(times) - min(times) if times and len(rows) >= _CAPTURE_MAX_PACKETS else seconds
    span = max(span, 0.5)
    return {
        "broadcast_pps": round(bcast / span, 2),
        "multicast_pps": round(mcast / span, 2),
        "stp_changes": tc_events,
        "duplicate_ips": [{"ip": ip, "macs": sorted(m)} for ip, m in sorted(macs.items()) if len(m) > 1][:20],
        "duration_s": round(span, 1),
    }


def layer2_probe(iface: str, seconds: int) -> dict:
    """Broadcast-Last, doppelte IPs, Spanning-Tree-Änderungen und Switch-Nachbar (LLDP/CDP)."""
    path = settings.capture_dir / "fault" / f"fault_{int(time.time())}.pcapng"
    pcap = capture_service.run_capture_window(
        iface, path, seconds, bpf="ether broadcast or ether multicast", max_packets=_CAPTURE_MAX_PACKETS
    )
    if pcap is None:
        return {"error": "Mitschnitt nicht möglich (dumpcap fehlt oder keine Rechte)"}
    try:
        rows = _tshark_fields(
            pcap, None, "frame.time_epoch", "eth.dst", "arp.src.proto_ipv4", "arp.src.hw_mac", "stp.flags.tc"
        )
        out = summarize_layer2(rows, seconds)
        # Getrennte Durchläufe: ein unbekanntes Feld (ältere tshark-Version) verhindert nicht den Rest.
        for dfilter, name, port in (
            ("lldp", "lldp.tlv.system.name", "lldp.port.id"),
            ("cdp", "cdp.deviceid", "cdp.portid"),
        ):
            found = next((r for r in _tshark_fields(pcap, dfilter, name, port) if r[0] or r[1]), None)
            if found:
                out["neighbor"] = {"name": found[0][:100], "port": found[1][:60]}
                break
        return out
    except (ToolNotFoundError, OSError) as exc:
        return {"error": str(exc)}
    finally:
        pcap.unlink(missing_ok=True)


def path_info(hops: list[dict], target_ip: str) -> dict:
    """Rein: Provider-Knoten, private Router davor und CGNAT aus den Hops ableiten."""
    private = 0
    for h in hops:
        ip = h.get("ip")
        if not ip:
            continue
        addr = ipaddress.ip_address(ip)
        if addr.version == 4 and addr in _CGNAT:
            return {"private_hops": private, "provider": ip, "cgnat": True}
        if auto_profile(ip) == "lan":
            private += 1
            continue
        return {"private_hops": private, "provider": ip if ip != target_ip else None, "cgnat": False}
    return {"private_hops": private, "provider": None, "cgnat": False}


def trace(host: str, queries: int = 10) -> dict:
    with session_scope() as db:
        tr = traceroute_service.run(db, host=host, queries=queries, source="manual")
        hops = [
            {
                "hop": h.hop_number,
                "ip": h.ip,
                "host": h.hostname,
                "count": h.sent or queries,
                "loss": round((h.loss_pct or 0) / 100 * (h.sent or queries)),
                "rtt_avg": h.latency_avg_ms,
                "net": " ".join(x for x in (h.asn, h.isp) if x),
            }
            for h in tr.hops
            if h.ip
        ]
        return {
            "target": host,
            "reached": bool(tr.dest_reached),
            "error": tr.error,
            "hops": wachtl_results.evaluate_hops(hops),
        }


def _mtu(host: str) -> dict:
    res = mtu_service.discover_path_mtu(host, 1000, 1500)
    keys = ("target", "ok", "path_mtu", "min_mtu", "max_mtu", "probe_count", "error")
    with session_scope() as db:
        db.add(MtuTest(**{k: res[k] for k in keys}))
    return {"ok": res["ok"], "path_mtu": res["path_mtu"], "error": res["error"]}


def _speedtest() -> dict:
    with session_scope() as db:
        r = speedtest_service.run_speedtest(db, source="manual")
        return {
            "ok": r.ok,
            "down": r.download_mbps,
            "up": r.upload_mbps,
            "ping": r.ping_ms,
            "server": r.server_name,
            "error": r.error,
        }


def _snmp(target: dict) -> dict[int, dict] | str:
    try:
        return snmp_client.read_ports(target["ip"] or target["host"], target["community"])
    except snmp_client.SnmpError as exc:
        return str(exc)


# --------------------------------------------------------------------------- #
# Verlauf aus allen gespeicherten Tests
# --------------------------------------------------------------------------- #

_RETRANS_CAUSE = {
    "LOCAL_NETWORK_ISSUE": "lan",
    "ISP_OR_WAN_LINK_ISSUE": "line",
    "UPLINK_CONGESTION": "line_load",
    "DOWNLINK_CONGESTION": "line_load",
    "REMOTE_SERVER_ISSUE": "service",
}
_HEADLINE = (
    ("loss_pct", "pct", "Verlust"),
    ("loss.avg", "pct", "Verlust"),
    ("availability", "pct", "verfügbar"),
    ("rtt.avg", "ms", "ø"),
    ("sip.avg", "ms", "SIP ø"),
    ("resp.avg", "ms", "Antwort ø"),
    ("down.avg", "mbps", "↓ ø"),
    ("up.avg", "mbps", "↑ ø"),
    ("recv.avg", "mbps", "ø"),
    ("rate.avg", "pct", "Rate ø"),
    ("mtu.last", "byte", "MTU"),
    ("lat.avg", "ms", "ø"),
)


def _headline(stats: dict) -> str:
    parts = [
        f"{label} {fmt(kind, stats[key])}"
        for key, kind, label in _HEADLINE
        if stats.get(key) is not None and not (key == "availability" and "loss_pct" in stats)
    ]
    return ", ".join(parts[:4])


def _segment_for(host: str, by_host: dict[str, str], nets: list) -> str:
    if host in by_host:
        return fault_analysis.ROLE_SEGMENT[by_host[host]]
    if not _is_ip(host):
        return "service"
    return {"lan": "lan", "private": "vpn", "public": "internet"}[scope_of(host, nets)]


def collect_history(
    db: Session, since: datetime, until: datetime, by_host: dict[str, str], nets: list, expected: dict
) -> dict:
    """Alle Tests mit Messwerten im Zeitraum, je Quelle einem Abschnitt zugeordnet."""
    base = customer_report.thresholds()
    checks = {c.id: c for c in db.execute(select(WachtlCheck)).scalars()}
    speed_params = {f"expected_{k}": expected[k] for k in ("down", "up") if expected.get(k)}
    items: list[dict] = []
    timed: list[dict] = []
    todo = [
        (group["type"], it)
        for group in customer_report.list_sources(db, since, until)
        for it in group["items"]
        # Von hier aus bewertet: Dauermessungen der Probes sehen eine andere Strecke.
        if it["count"] and not it.get("device")
    ]
    for type_, it in todo[:MAX_HISTORY_SOURCES]:
        spec = TYPES[type_]
        params = speed_params if type_ == "speedtest" else {}
        args = (params,) if type_ == "speedtest" else ()
        name, detail, recs, extra, _x = customer_report.collect_source(
            db, type_, it["id"], since, until, *args
        )
        stats = compute_stats(spec, recs)
        stats.update(extra)
        cause = None
        host = detail
        if type_ == "speedtest":
            seg, cause = "line", "line_speed"
        elif type_ == "retransmission":
            cause = _RETRANS_CAUSE.get(str(extra.get("classification")))
            seg = fault_analysis.CAUSES[cause][0] if cause else "lan"
        elif type_ == "health":
            seg = "dns" if it["detail"].startswith("DNS") else "service"
        elif type_ == "voip":
            seg = "service"
        elif type_ == "wachtl":
            chk = checks.get(int(it["id"].partition(":")[2]))
            host = chk.target if chk else ""
            role = chk.role if chk else "target"
            seg = {"gateway": "lan", "reference": "internet"}.get(role) or _segment_for(host, by_host, nets)
        else:
            if type_ == "iperf":
                host = it["id"].partition("|")[2]
            elif type_ in ("traceroute", "mtu"):
                host = it["id"]
            seg = _segment_for(host, by_host, nets)

        # VPN-Ziele haben private Adressen, laufen aber übers Internet: LAN-Grenzwerte wären zu streng.
        _prof, th = profile_thresholds(base, type_, {"profile": "wan"} if seg == "vpn" else {}, host)
        outages = detect_outages(spec, recs) if type_ in ("ping", "wan") else []
        # Ausfälle werden getrennt über alle Quellen abgeglichen (attribute_outages) und dürfen hier nicht
        # noch einmal als Paketverlust zählen: bewertet wird nur die Zeit dazwischen.
        judged = stats
        if outages:
            spans = [(o["from"], o["from"] + o["duration_s"]) for o in outages]
            rest = [r for r in recs if not any(a <= r["t"] < b for a, b in spans)]
            judged = compute_stats(spec, rest) if rest else stats
        worst = [
            f
            for f in evaluate(type_, name, judged, [], th, params)
            if f["severity"] in ("critical", "warning")
        ]
        severity = "ok"
        # Pfad/MTU belegen für sich keinen Fehler (ICMP-Filter, PPPoE), Retransmissions ohne erkannte
        # Ursache lassen sich keinem Abschnitt zuordnen: beides wird nur angezeigt.
        if worst and type_ not in ("traceroute", "mtu") and not (type_ == "retransmission" and not cause):
            severity = max((f["severity"] for f in worst), key=("ok", "warning", "critical").index)
        items.append(
            {
                "type": type_,
                "type_label": spec.label,
                "label": f"{spec.label} {name}",
                "name": name,
                "detail": detail,
                "segment": seg,
                "cause": cause,
                "severity": severity,
                "text": _headline(stats),
                "count": int(stats.get("count") or 0),
                "outages": len(outages),
                "outage_s": round(sum(o["duration_s"] for o in outages)),
                # LAN-Geräte (PC, Telefon) dürfen zeitweise aus sein: nur schwaches Indiz.
                "always_down": type_ in ("ping", "wan") and not (stats.get("availability") or 0),
                "device": seg == "lan" and type_ in ("ping", "wan"),
                "independent": type_ in ("speedtest", "retransmission", "wachtl"),
            }
        )
        if type_ in ("ping", "wan"):
            timed.append(
                {
                    "name": name,
                    "segment": seg,
                    "outages": [[o["from"], o["from"] + o["duration_s"]] for o in outages],
                    "always_down": not (stats.get("availability") or 0),
                }
            )

    return {
        "since": since.timestamp(),
        "until": until.timestamp(),
        "items": items,
        "skipped": max(0, len(todo) - MAX_HISTORY_SOURCES),
        "outages": fault_analysis.attribute_outages(timed)[:500],
        "incidents": _wachtl_incidents(db, since, until),
    }


def _wachtl_incidents(db: Session, since: datetime, until: datetime) -> list[dict]:
    """Störungen aus Sicht der Wachtl-PCs, je Standort und Ursache zusammengefasst."""
    since = max(since, until - timedelta(days=settings.wachtl_incident_max_days))
    hosts = {p.id: p.hostname for p in db.execute(select(WachtlProbe)).scalars()}
    groups: dict[tuple, dict] = {}
    for inc in wachtl_service.incidents(db, since, until):
        if inc["cause"] not in ("lan", "wan"):
            continue  # "Ziel" ist mehrdeutig, "keine Messwerte" heißt meist: PC aus
        site = inc["scope"] == "site"
        g = groups.setdefault((inc["site_name"], inc["cause"], site), {"n": 0, "min": 0, "pcs": set()})
        g["n"] += 1
        g["min"] += inc["minutes"]
        g["pcs"] |= {hosts.get(p, "?") for p in inc["probe_ids"]}
    out = []
    for (site_name, cause, site), g in groups.items():
        pcs = sorted(g["pcs"])
        who = "alle PCs gleichzeitig" if site else ", ".join(pcs[:3]) + (" …" if len(pcs) > 3 else "")
        what = "Router/LAN" if cause == "lan" else "Internet (Router erreichbar)"
        out.append(
            {
                "cause": "line" if cause == "wan" else "lan" if site or len(pcs) > 1 else "lan_device",
                "count": g["n"],
                "minutes": g["min"],
                "text": f"Wachtl-Clients, Standort {site_name}: {g['n']} "
                f"Störung{'' if g['n'] == 1 else 'en'} {what}, "
                f"zusammen {fmt_duration(g['min'] * 60)} – betroffen: {who}.",
            }
        )
    return out


# --------------------------------------------------------------------------- #
# Orchestrierung
# --------------------------------------------------------------------------- #


def _select_probes(ids: list[int] | None) -> list[dict]:
    """Gewünschte Probes (``None`` = alle verbundenen); nicht verbundene tragen ``error``."""
    with session_scope() as db:
        q = select(RemoteProbe).where(RemoteProbe.status == "active").order_by(RemoteProbe.id)
        rows = [
            p for p in db.execute(q).scalars() if (probe_hub.is_online(p) if ids is None else p.id in ids)
        ]
        return [
            {
                "id": p.id,
                "name": p.name,
                "location": p.location,
                "kind": p.kind,
                "address": probe_hub.reachable_address(p) if probe_hub.is_online(p) else None,
                "error": None if probe_hub.is_online(p) else "nicht mit dem Master verbunden",
            }
            for p in rows
        ]


def _probe_jobs(
    probes: list[dict], targets: list[dict], seconds: int
) -> tuple[list[tuple[dict, Any]], float]:
    """Messaufträge an alle verbundenen Probes → (Paare, gemeinsamer Startzeitpunkt)."""
    active = [p for p in probes if not p["error"]]
    if not active:
        return [], time.time()
    start_at = time.time() + _PROBE_LEAD_S
    out = []
    for p in active:
        wanted = [
            {"key": f"t:{t['id']}", "host": t["ip"] or t["host"], "port": t.get("port")}
            for t in targets
            if _for_probe(p, t)
        ]
        wanted += [
            {"key": f"probe:{o['id']}", "host": o["address"]} for o in active if o is not p and o["address"]
        ]
        out.append(
            (p, probe_hub.hub.submit(p["id"], "measure", {"targets": wanted, "seconds": seconds}, start_at))
        )
    return out, start_at


def _for_probe(p: dict, t: dict) -> bool:
    """Ziele, die von dieser Probe aus etwas aussagen."""
    if t["role"] == "gateway" or t.get("probe_id"):
        return False  # eigener Router und andere Probes kommen gesondert dazu
    if p["kind"] == "lan":
        return True
    return t["role"] == "reference" or (t["role"] == "service" and t["scope"] == "public")


def _probe_result(p: dict, res: probe_link.MeasureResult, targets: list[dict], probes: list[dict]) -> None:
    """Antwort einer Probe in die Form von ``fault_probes.views`` bringen."""
    by_key = {f"t:{t['id']}": (t["role"], t["name"]) for t in targets}
    by_key |= {f"probe:{o['id']}": ("peer", o["name"]) for o in probes}
    by_key |= {"gateway": ("gateway", "Router"), "master": ("master", "Messgerät")}
    kinds = {f"probe:{o['id']}": o["kind"] for o in probes}
    p.update(own=res.own.model_dump(), dns=[s.model_dump() for s in res.dns], l2=res.l2.model_dump())
    p["warnings"] = res.warnings
    p["targets"] = [
        {
            "key": t.key,
            "role": by_key[t.key][0],
            "name": by_key[t.key][1],
            "host": t.host,
            "near": kinds.get(t.key, "lan") == "lan",
            "idle": fault_analysis.series_stats(t.series),
            "tcp": t.tcp.model_dump() if t.tcp else None,
        }
        for t in res.targets
        if t.key in by_key
    ]


def _probe_throughput(probes: list[dict], progress: Callable[[int, str], None]) -> None:
    """Durchsatz Master ↔ Probe, nacheinander – gleichzeitig würden sie sich die Leitung teilen."""
    todo = [p for p in probes if not p["error"]]
    if not todo:
        return
    try:
        with iperf3_server.temporary() as port:
            for i, p in enumerate(todo):
                progress(68 + i * 4 // len(todo), f"Durchsatz messen: {p['name']}")
                # Über das Internet begrenzt sonst das TCP-Fenster einer einzelnen Verbindung.
                params = {"port": port, "seconds": 8, "parallel": 1 if p["kind"] == "lan" else 4}
                job = probe_hub.hub.submit(p["id"], "throughput", params)
                try:
                    res = probe_hub.hub.wait(job, 60).model_dump()
                    if res["error"]:
                        res["error"] += f" (TCP-Port {port} zum Master freigegeben?)"
                except probe_hub.ProbeError as exc:
                    res = {"to_master": None, "from_master": None, "retransmits": None, "error": str(exc)}
                p["throughput"] = res
    except (ToolNotFoundError, OSError, TimeoutError) as exc:
        for p in todo:
            p.setdefault("throughput", {"error": f"iperf3-Server nicht verfügbar: {exc}"})


def _probe_speedtests(probes: list[dict], warnings: list[str]) -> None:
    """Internetanschluss der anderen Standorte: Vergleichswert für den VPN-Durchsatz."""
    for p in probes:
        if p["error"] or p["kind"] != "remote":
            continue
        try:
            res = probe_hub.hub.wait(probe_hub.hub.submit(p["id"], "speedtest", {}), 150).model_dump()
            if not res["ok"]:
                raise probe_hub.ProbeError(res["error"] or "ohne Ergebnis")
            p["speed"] = res
        except probe_hub.ProbeError as exc:
            warnings.append(f"Speedtest am Standort {p['name']} fehlgeschlagen: {exc}")


def _targets(config: dict, own: dict, provider: str | None, probes: list[dict]) -> list[dict]:
    nets = _nets(own)
    out: list[dict] = []

    def add(role: str, name: str, host: str, **kw) -> None:
        ip = host if _is_ip(host) else _resolve(host)
        out.append(
            {
                "id": len(out),
                "role": role,
                "name": name,
                "host": host,
                "ip": ip,
                "scope": scope_of(ip, nets),
                **kw,
            }
        )

    if own.get("gateway"):
        add("gateway", "Router", own["gateway"])
    if provider:
        add("provider", "Provider", provider)
    for name, host in REFERENCES:
        add("reference", name, host, port=443)
    probe_ips = {p["address"] for p in probes if p["address"]}
    for p in probes:
        if p["address"]:
            role = "lan" if p["kind"] == "lan" else "vpn"
            add(role, p["name"], p["address"], port=None, community="", probe_id=p["id"])
    for t in config.get("targets") or []:
        host = validate_network_target(t["host"])
        if host in probe_ips:
            continue  # steht dort schon eine Probe
        if t["role"] in ("switch", "lan", "wlan") and host == own.get("gateway"):
            continue  # Router doppelt angegeben
        add(
            t["role"],
            (t.get("name") or host).strip(),
            host,
            port=t.get("port"),
            community=t.get("community") or "",
        )
    return out


def _with_stats(series: list[float | None], start_ts: float, period: float) -> dict:
    return {**fault_analysis.series_stats(series), "start": start_ts, "period_s": period, "series": series}


def collect(config: dict, progress: Callable[[int, str], None]) -> dict:
    """Führt alle Messungen aus und liefert die Eingabe für ``fault_analysis.diagnose``."""
    seconds = int(config["duration_s"])
    warnings: list[str] = []
    started = utcnow()

    progress(3, "Umgebung ermitteln (Schnittstelle, Router, Netzwerkpfad)")
    iface = capture_service.validate_iface(
        config.get("interface") or capture_service.resolve_default_interface()
    )
    own = environment(iface)
    link0 = link_counters(iface)
    ref_ip = REFERENCES[0][1]
    try:
        route = trace(ref_ip)
    except Exception as exc:  # noqa: BLE001 - optionaler Teil
        log.warning("Netzwerkpfad nicht ermittelbar: %s", exc)
        route = {"target": ref_ip, "reached": False, "error": str(exc), "hops": []}
    path = {**route, **path_info(route["hops"], ref_ip)}
    if route["error"]:
        warnings.append(f"Netzwerkpfad nicht ermittelbar: {route['error']}")
    probes = _select_probes(config.get("probe_ids"))
    targets = _targets(config, own, path["provider"], probes)
    switches = [t for t in targets if t["role"] == "switch" and t["community"]]

    # Ein geplanter Speedtest während der Leerlaufmessung würde die Werte verfälschen.
    with session_scope() as db:
        have_lock = kvstore.acquire_lock(db, speedtest_service.SPEEDTEST_LOCK, ttl_s=600)
    if not have_lock:
        warnings.append(
            "Während der Messung lief ein anderer Speedtest – Latenzwerte können dadurch erhöht sein."
        )
    speed = None
    jobs: list[tuple[dict, Any]] = []
    try:
        with ThreadPoolExecutor(max_workers=2 * len(targets) + 8) as pool:
            before = list(pool.map(_snmp, switches))

            progress(15, f"Alle Abschnitte gleichzeitig messen ({fmt_duration(seconds)})")
            jobs, start_at = _probe_jobs(probes, targets, seconds)
            time.sleep(max(0.0, start_at - time.time()))
            t_idle = time.time()
            pings = [pool.submit(ping_series, t["ip"] or t["host"], seconds) for t in targets]
            attempts = 5
            tcps = {
                t["id"]: pool.submit(tcp_probe, t["ip"] or t["host"], t["port"], attempts, seconds / attempts)
                for t in targets
                if t.get("port")
            }
            resolvers = dns_servers()
            dns_f = [pool.submit(dns_probe, s) for s in dict.fromkeys([*resolvers, *PUBLIC_DNS])]
            # LLDP wird meist alle 30 s gesendet, deshalb mindestens 35 s mithören.
            l2_f = pool.submit(layer2_probe, iface, min(max(seconds, 35), 120))

            errors = set()
            for t, ping_f in zip(targets, pings, strict=True):
                series, period, err = ping_f.result()
                t["idle"] = _with_stats(series, t_idle, period)
                if err:
                    errors.add(err)
                t["tcp"] = tcps[t["id"]].result() if t["id"] in tcps else None
            warnings += [f"Ping: {e}" for e in sorted(errors)[:3]]
            dns = [f.result() for f in dns_f]
            if not resolvers:
                warnings.append(
                    "DNS-Server des Systems nicht ermittelbar: interne Namensauflösung nicht geprüft."
                )
            l2 = l2_f.result()
            if l2.get("error"):
                warnings.append(
                    f"Broadcasts, Schleifen und doppelte IP-Adressen nicht geprüft: {l2['error']}"
                )

            if jobs:
                progress(62, "Messwerte der Probes einsammeln")
            # Kürzer als 35 s misst wegen LLDP keine Probe; danach bleibt Zeit für das Abliefern.
            deadline = start_at + max(seconds, 35) + 100
            for p, job in jobs:
                try:
                    _probe_result(p, probe_hub.hub.wait(job, deadline - time.time()), targets, probes)
                    warnings += [f"{p['name']}: {w}" for w in p.pop("warnings")]
                except probe_hub.ProbeError as exc:
                    p["error"] = str(exc)

            progress(65, "Maximale Paketgröße prüfen (MTU)")
            mtu_targets = [
                t for t in targets if t["idle"]["recv"] and (t["role"] == "vpn" or t["host"] == ref_ip)
            ]
            for t, res in zip(
                mtu_targets, pool.map(_mtu, [t["ip"] or t["host"] for t in mtu_targets]), strict=True
            ):
                t["mtu"] = res

            if config.get("throughput", True):
                _probe_throughput(probes, progress)

            if config.get("speedtest", True) and have_lock:
                progress(72, "Internetanschluss unter Last messen (Speedtest)")
                under_load = [
                    t
                    for t in targets
                    if t["role"] in ("gateway", "provider", "reference") and t["idle"]["recv"]
                ]
                speed_f = pool.submit(_speedtest)
                time.sleep(3)  # Serverauswahl abwarten, erst dann liegt Last an
                t_load = time.time()
                loads = [pool.submit(ping_series, t["ip"] or t["host"], _LOAD_PING_S) for t in under_load]
                for t, load_f in zip(under_load, loads, strict=True):
                    series, period, _err = load_f.result()
                    t["load"] = _with_stats(series, t_load, period)
                result = speed_f.result()
                if result["ok"]:
                    speed = result
                else:
                    warnings.append(f"Speedtest fehlgeschlagen: {result['error']}")
                    # Ohne Last sagen die Pings nichts über das Verhalten unter Last aus.
                    for t in under_load:
                        t.pop("load", None)
                if any(p["kind"] == "remote" and not p["error"] for p in probes):
                    progress(85, "Internetanschluss der anderen Standorte messen")
                    _probe_speedtests(probes, warnings)
            after = list(pool.map(_snmp, switches))
    finally:
        for _p, job in jobs:
            probe_hub.hub.cancel(job)
        if have_lock:
            with session_scope() as db:
                kvstore.release_lock(db, speedtest_service.SPEEDTEST_LOCK)

    switch_out = []
    for t, a, b in zip(switches, before, after, strict=True):
        entry: dict = {"name": t["name"], "host": t["host"]}
        if isinstance(a, str):
            entry["error"] = a
        elif isinstance(b, str):
            entry["error"] = b
        else:
            entry["ports"] = snmp_client.compare_ports(a, b)
        switch_out.append(entry)
    apply_link_delta(own, link0, link_counters(iface))

    progress(92, "Gespeicherte Tests einbeziehen")
    expected = {k: config.get(f"expected_{k}") for k in ("down", "up")}
    history: dict = {}
    hours = int(config.get("history_hours") or 0)
    if hours:
        by_host = {h: t["role"] for t in reversed(targets) for h in (t["host"], t["ip"]) if h}
        try:
            with session_scope() as db:
                # Nur bis zum Beginn: die eigene Lastmessung soll den Verlauf nicht färben.
                history = collect_history(
                    db, started - timedelta(hours=hours), started, by_host, _nets(own), expected
                )
        except Exception as exc:  # noqa: BLE001 - die Live-Messung bleibt auswertbar
            log.exception("Verlauf nicht auswertbar")
            warnings.append(f"Gespeicherte Tests nicht auswertbar: {exc}")

    for t in targets:
        t.pop("community", None)
    return {
        "version": 1,
        "netprobe_version": __version__,
        "started": started.timestamp(),
        "finished": utcnow().timestamp(),
        "duration_s": seconds,
        "thresholds": customer_report.thresholds(),
        "expected": expected,
        "own": own,
        "targets": targets,
        "l2": l2,
        "switches": switch_out,
        "probes": probes,
        "dns": dns,
        "path": path,
        "speed": speed,
        "history": history,
        "warnings": warnings,
    }


def public_config(config: dict) -> dict:
    """Eingaben ohne SNMP-Community (für Datenbank, Anzeige und Wiederverwendung)."""
    out = dict(config)
    out["targets"] = [{k: v for k, v in t.items() if k != "community"} for t in config.get("targets") or []]
    return out


def _update(run_id: int, **values) -> None:
    with session_scope() as db:
        row = db.get(FaultRun, run_id)
        if row is not None:
            for k, v in values.items():
                setattr(row, k, v)


def run(run_id: int, config: dict) -> None:
    """Führt den Lauf aus und speichert das Ergebnis; Fehler landen am Lauf, nie beim Aufrufer."""
    try:
        data = collect(config, lambda pct, text: _update(run_id, progress=pct, phase=text))
        verdict = fault_analysis.diagnose(data)
        _update(
            run_id,
            status="done",
            progress=100,
            phase="",
            finished_at=utcnow(),
            level=verdict["level"],
            headline=verdict["headline"][:400],
            results_json=json.dumps({"data": data, "verdict": verdict}, ensure_ascii=False),
        )
        log.info("Fehlersuche %s fertig: %s", run_id, verdict["headline"])
    except Exception as exc:  # noqa: BLE001
        log.exception("Fehlersuche %s fehlgeschlagen", run_id)
        _update(run_id, status="error", phase="", finished_at=utcnow(), error=str(exc)[:1000])


def start(db: Session, config: dict) -> FaultRun:
    """Legt den Lauf an, merkt sich die Ziele und startet die Messung im Hintergrund."""
    for t in config.get("targets") or []:
        validate_network_target(t["host"])
    if config.get("interface"):
        capture_service.validate_iface(config["interface"])
    if not _run_lock.acquire(blocking=False):
        raise FaultBusy("Es läuft bereits eine Fehlersuche.")
    try:
        stored = public_config(config)
        kvstore.set_value(db, CONFIG_KEY, stored)
        row = FaultRun(status="running", phase="Start", config_json=json.dumps(stored, ensure_ascii=False))
        db.add(row)
        db.commit()
        db.refresh(row)
        run_id = row.id

        def _job() -> None:
            try:
                run(run_id, config)
            finally:
                _run_lock.release()

        threading.Thread(target=_job, name=f"fault-{run_id}", daemon=True).start()
    except BaseException:
        _run_lock.release()
        raise
    return row


def close_interrupted() -> None:
    """Beim Start: durch einen Neustart abgebrochene Läufe abschließen."""
    with session_scope() as db:
        for row in db.execute(select(FaultRun).where(FaultRun.status == "running")).scalars():
            row.status, row.phase = "error", ""
            row.error = "Durch einen Neustart von netprobe abgebrochen."


def monitor_candidates(data: dict) -> list[tuple[str, str]]:
    """Ziele für die Dauerüberwachung: alles, was in der Messung geantwortet hat."""
    seen: set[str] = set()
    out = []
    for t in data.get("targets") or []:
        if (t.get("idle") or {}).get("recv") and t["host"] not in seen:
            seen.add(t["host"])
            role = fault_analysis.ROLES[t["role"]]
            name = role if t["name"] in (role, "Provider") else f"{role}: {t['name']}"
            out.append((name[:128], t["host"]))
    return out


def start_monitoring(db: Session, data: dict) -> tuple[list[PingJob], int]:
    """Dauerpings anlegen bzw. fortsetzen → (zu startende Jobs, bereits laufende)."""
    existing: dict[str, PingJob] = {}
    for j in db.execute(select(PingJob).where(PingJob.device_id.is_(None)).order_by(PingJob.id)).scalars():
        if j.host not in existing or j.status == "running":
            existing[j.host] = j
    todo, running = [], 0
    for name, host in monitor_candidates(data):
        job = existing.get(host)
        if job is not None and job.status == "running":
            running += 1
            continue
        if job is None:
            job = PingJob(name=name, host=host, interval_s=1.0)
            db.add(job)
        job.status = "running"
        todo.append(job)
    db.commit()
    return todo, running

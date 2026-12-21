"""Kundenbericht: Datensammlung, Snapshot, Erzeugung und Kontrolle.

Ablauf (wie beim Routing-Analyzer-Nachweis):

1. **Auswahl** – der Prüfer wählt Zeitraum, Quellen (je Test die Kennzahlen,
   Einzeldiagramme, Messwert-Tabelle, Kommentar) und optional Überlagerungs-
   diagramme mehrerer Quellen.
2. **Vorschau** – :func:`build_snapshot` + Rendering ohne Speichern (Wasserzeichen
   "Entwurf").
3. **Erzeugen** – Snapshot wird als kanonisches JSON gespeichert, die SHA-256-Prüfsumme
   darüber erscheint im Bericht; HTML (und PDF, falls WeasyPrint vorhanden) wird
   geschrieben, die Prüfsumme der HTML-Datei ebenfalls gespeichert.
4. **Kontrolle** – :func:`verify` rechnet beide Prüfsummen nach. So lässt sich belegen,
   dass ein vorgelegter Bericht nicht nachträglich verändert wurde.

Die Rohdaten werden nur gelesen; der Bericht ist ein unveränderlicher Snapshot und
bleibt auch nach Ablauf der Retention vollständig.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import __version__
from app.core.config import settings
from app.core.logging import get_logger
from app.core.timeutils import to_local, utcnow
from app.models.health_check import HealthCheckResult, HealthProbe
from app.models.iperf import IperfResult
from app.models.mtu import MtuTest
from app.models.ping import PingJob
from app.models.remote_probe import RemoteProbe
from app.models.report import Report
from app.models.retransmission import RetransmissionTest
from app.models.speedtest import SpeedtestResult
from app.models.traceroute import Traceroute, TracerouteHop
from app.models.voip import VoipServer, VoipTest
from app.models.wachtl import WachtlCheck, WachtlProbe, WachtlSample, WachtlSite
from app.models.wan import WanResult, WanTarget
from app.services import kvstore, ping_history, wachtl_service
from app.services.device_sync import device_names
from app.services.report_charts import color, merge_buckets
from app.services.report_spec import (
    PROFILE_PARAM_KEYS,
    PROFILE_TYPES,
    PROFILES,
    SEVERITY_ORDER,
    TYPES,
    build_table,
    compute_stats,
    detect_outages,
    evaluate,
    overall,
    profile_thresholds,
)

log = get_logger("netprobe.customer_report")

PROFILE_KEY = "report_profile"
MAX_BLOCKS = 40
MAX_OVERLAYS = 12
MAX_OVERLAY_SERIES = 10
CHART_POINTS = 480
OUTAGE_TYPES = {"ping", "wan", "voip", "health", "wachtl"}


class CustomReportError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Hilfen
# --------------------------------------------------------------------------- #


def _epoch(dt: datetime | None) -> float | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def _iso_epoch(s: str) -> float:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return _epoch(dt) or 0.0


def _v(x: float | int | None) -> list | None:
    return None if x is None else [float(x), float(x), float(x)]


def _rec(t: float, ok: bool | None, v: dict, note: str = "", w: int = 1, lost: int | None = None) -> dict:
    return {
        "t": t,
        "ok": ok,
        "v": {k: val for k, val in v.items() if val is not None},
        "note": note,
        "w": w,
        "lost": lost,
    }


def _clean_params(spec, params: dict) -> dict:
    """Nur bekannte Parameter übernehmen; Zahlen prüfen, Profil gegen die Liste."""
    out: dict = {}
    numeric = {p.key for p in spec.params}
    if spec.key in PROFILE_TYPES:
        numeric |= {k for k in PROFILE_PARAM_KEYS if k != "profile"}
        prof = params.get("profile")
        if prof not in (None, ""):
            if prof not in PROFILES:
                raise CustomReportError(f"Unbekanntes Bewertungsprofil '{prof}'.")
            out["profile"] = prof
    for k in numeric:
        v = params.get(k)
        if v in (None, ""):
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise CustomReportError(f"Ungültiger Wert für '{k}'.") from None
        if not (0 <= f <= 1_000_000):
            raise CustomReportError(f"Wert für '{k}' außerhalb des zulässigen Bereichs.")
        out[k] = f
    return out


def thresholds() -> dict:
    return {
        "loss_warn_pct": settings.report_ping_loss_warn_pct,
        "latency_warn_ms": settings.diagnostics_ping_latency_warn_ms,
        "jitter_warn_ms": settings.report_jitter_warn_ms,
        "udp_loss_warn_pct": settings.report_udp_loss_warn_pct,
        "tcp_retrans_warn": settings.report_tcp_retransmit_warn,
        "mtu_info_below": settings.report_mtu_info_below,
        "retrans_warn_pct": settings.retrans_warn_threshold_pct,
        "retrans_alert_pct": settings.retrans_alert_threshold_pct,
    }


def get_profile(db: Session) -> dict:
    raw = kvstore.get_value(db, PROFILE_KEY, {}) or {}
    return {
        "company": str(raw.get("company") or ""),
        "company_address": str(raw.get("company_address") or ""),
        "tester": str(raw.get("tester") or ""),
        "footer_note": str(raw.get("footer_note") or ""),
    }


def set_profile(db: Session, profile: dict) -> dict:
    clean = {
        k: str(profile.get(k) or "").strip()[:500]
        for k in ("company", "company_address", "tester", "footer_note")
    }
    kvstore.set_value(db, PROFILE_KEY, clean)
    return clean


def _fine_points(since: datetime, until: datetime) -> int:
    """Auflösung für paketbasierte Quellen: 1 Minute, höchstens 20 000 Eimer."""
    return int(min(20000, max(50, math.ceil((until - since).total_seconds() / 60))))


# --------------------------------------------------------------------------- #
# Datensätze je Testart
# --------------------------------------------------------------------------- #
# Jede Funktion liefert (name, detail, records, extra_stats, extra).


def _at(db: Session, name: str, device_id: int | None) -> str:
    """Name einer Quelle, bei Messung durch eine Probe mit deren Namen."""
    probe = db.get(RemoteProbe, device_id) if device_id is not None else None
    return f"{name} · {probe.name}" if probe else name


def _split_device(item: str) -> tuple[str, int | None]:
    """``"all@3"`` → Quelle der Probe 3; ohne Zusatz misst dieses Gerät."""
    base, sep, device = item.rpartition("@")
    return (base, int(device)) if sep and device.isdigit() else (item, None)


def _src_ping(db: Session, item: str, since: datetime, until: datetime):
    job = db.get(PingJob, int(item))
    if job is None:
        raise CustomReportError(f"Dauerping-Job {item} nicht gefunden.")
    recs = []
    for p in ping_history.series(db, job.id, since, until, _fine_points(since, until)):
        cnt = int(p["count"] or 0)
        if not cnt:
            continue
        loss = int(p["loss"] or 0)
        rtt = [p["rtt_avg"], p["rtt_min"], p["rtt_max"]] if p["rtt_avg"] is not None else None
        recs.append(
            _rec(
                _iso_epoch(p["ts"]), loss < cnt, {"rtt": rtt, "loss": _v(loss / cnt * 100)}, w=cnt, lost=loss
            )
        )
    return _at(db, job.name, job.device_id), job.host, recs, {}, {}


def _src_wan(db: Session, item: str, since: datetime, until: datetime):
    tgt = db.get(WanTarget, int(item))
    if tgt is None:
        raise CustomReportError(f"WAN-Ziel {item} nicht gefunden.")
    rows = db.execute(
        select(
            WanResult.ts,
            WanResult.ok,
            WanResult.loss_pct,
            WanResult.rtt_min,
            WanResult.rtt_avg,
            WanResult.rtt_max,
            WanResult.jitter_ms,
            WanResult.error,
        )
        .where(WanResult.target_id == tgt.id, WanResult.ts >= since, WanResult.ts <= until)
        .order_by(WanResult.ts)
    ).all()
    recs = [
        _rec(
            _epoch(ts) or 0,
            ok,
            {
                "rtt": [avg, mn if mn is not None else avg, mx if mx is not None else avg]
                if avg is not None
                else None,
                "jitter": _v(jit),
                "loss": _v(loss),
            },
            err or "",
        )
        for ts, ok, loss, mn, avg, mx, jit, err in rows
    ]
    return _at(db, tgt.name, tgt.device_id), tgt.host, recs, {}, {}


def _src_speedtest(db: Session, item: str, since: datetime, until: datetime, params: dict | None = None):
    rows = (
        db.execute(
            select(SpeedtestResult)
            .where(
                SpeedtestResult.ts >= since,
                SpeedtestResult.ts <= until,
                SpeedtestResult.device_id.is_(_split_device(item)[1]),
            )
            .order_by(SpeedtestResult.ts)
        )
        .scalars()
        .all()
    )
    recs = [
        _rec(
            _epoch(r.ts) or 0,
            r.ok,
            {
                "down": _v(r.download_mbps),
                "up": _v(r.upload_mbps),
                "ping": _v(r.ping_ms),
                "jitter": _v(r.jitter_ms),
            },
            r.error or (r.server_name or ""),
        )
        for r in rows
    ]
    params = params or {}
    extra_stats: dict = {}
    exp_d, exp_u = params.get("expected_down"), params.get("expected_up")
    oks = [r for r in rows if r.ok]
    if oks:
        downs = [r.download_mbps for r in oks if r.download_mbps is not None]
        ups = [r.upload_mbps for r in oks if r.upload_mbps is not None]
        if exp_d and downs:
            extra_stats["down_share"] = round(sum(downs) / len(downs) / exp_d * 100, 2)
        if exp_u and ups:
            extra_stats["up_share"] = round(sum(ups) / len(ups) / exp_u * 100, 2)
        if exp_d or exp_u:
            extra_stats["below_90"] = sum(
                1
                for r in oks
                if (exp_d and r.download_mbps is not None and r.download_mbps < 0.9 * exp_d)
                or (exp_u and r.upload_mbps is not None and r.upload_mbps < 0.9 * exp_u)
            )
    servers = sorted({r.server_name for r in rows if r.server_name})
    detail = (
        ", ".join(servers[:3]) + (" …" if len(servers) > 3 else "") if servers else "Ookla-Server automatisch"
    )
    return _at(db, "Internetanschluss", _split_device(item)[1]), detail, recs, extra_stats, {}


def _src_iperf(db: Session, item: str, since: datetime, until: datetime):
    proto, _, host = item.partition("|")
    rows = (
        db.execute(
            select(IperfResult)
            .where(
                IperfResult.protocol == proto,
                IperfResult.host == host,
                IperfResult.ts >= since,
                IperfResult.ts <= until,
            )
            .order_by(IperfResult.ts)
        )
        .scalars()
        .all()
    )
    recs = []
    for r in rows:
        direction = "Download" if r.reverse else "Upload"
        note = (
            r.error or f"{direction}, {r.duration_s} s, {r.parallel} Stream{'s' if r.parallel != 1 else ''}"
        )
        recs.append(
            _rec(
                _epoch(r.ts) or 0,
                r.ok,
                {
                    "sent": _v(r.sent_mbps),
                    "recv": _v(r.recv_mbps),
                    "jitter": _v(r.jitter_ms),
                    "lost": _v(r.lost_percent),
                    "retrans": _v(r.retransmits),
                },
                note,
            )
        )
    return f"{host} ({proto.upper()})", f"iperf3-Server {host}", recs, {}, {}


def _src_voip(db: Session, item: str, since: datetime, until: datetime):
    srv = db.get(VoipServer, int(item))
    if srv is None:
        raise CustomReportError(f"VoIP-Server {item} nicht gefunden.")
    rows = (
        db.execute(
            select(VoipTest)
            .where(VoipTest.server_id == srv.id, VoipTest.ts >= since, VoipTest.ts <= until)
            .order_by(VoipTest.ts)
        )
        .scalars()
        .all()
    )
    recs = [
        _rec(
            _epoch(r.ts) or 0,
            r.ok,
            {
                "sip": _v(r.sip_response_ms),
                "tls": _v(r.tls_handshake_ms),
                "rtt": _v(r.rtt_avg_ms),
                "loss": _v(r.loss_pct),
            },
            r.error or (f"SIP {r.sip_response_code}" if r.sip_response_code else ""),
        )
        for r in rows
    ]
    extra: dict = {}
    regs = [r for r in rows if r.registration_ok is not None]
    if regs:
        ok = sum(1 for r in regs if r.registration_ok)
        extra["registration"] = f"{ok} von {len(regs)} erfolgreich"
    certs = [r for r in rows if r.tls_cert_expiry is not None]
    if certs:
        exp = certs[-1].tls_cert_expiry
        assert exp is not None
        extra["cert_expiry"] = to_local(exp).strftime("%d.%m.%Y")
        extra["cert_days"] = round(((_epoch(exp) or 0) - (_epoch(utcnow()) or 0)) / 86400, 1)
    detail = f"{srv.host} (SIP {srv.sip_port}/{srv.sip_transport.upper()})"
    return _at(db, srv.name, srv.device_id), detail, recs, extra, {}


def _src_health(db: Session, item: str, since: datetime, until: datetime):
    probe = db.get(HealthProbe, int(item))
    if probe is None:
        raise CustomReportError(f"Dienst-Prüfung {item} nicht gefunden.")
    rows = (
        db.execute(
            select(HealthCheckResult)
            .where(
                HealthCheckResult.probe_id == probe.id,
                HealthCheckResult.ts >= since,
                HealthCheckResult.ts <= until,
            )
            .order_by(HealthCheckResult.ts)
        )
        .scalars()
        .all()
    )
    recs = [
        _rec(_epoch(r.ts) or 0, r.ok, {"resp": _v(r.response_ms)}, r.error or (r.status or "")) for r in rows
    ]
    extra = {"last_status": (rows[-1].status or rows[-1].error or "") if rows else None}
    return _at(db, probe.name, probe.device_id), f"{probe.check_type.upper()} {probe.target}", recs, extra, {}


def _src_wachtl(db: Session, item: str, since: datetime, until: datetime):
    pid, _, cid = item.partition(":")
    probe = db.get(WachtlProbe, int(pid))
    check = db.get(WachtlCheck, int(cid or 0))
    if probe is None or check is None:
        raise CustomReportError(f"Wachtl-Messung {item} nicht gefunden.")
    site = db.get(WachtlSite, probe.site_id)
    recs = []
    for p in wachtl_service.series(db, probe.id, check.id, since, until, _fine_points(since, until)):
        cnt = int(p["count"] or 0)
        if not cnt:
            continue
        loss = int(p["loss"] or 0)
        rtt = [p["rtt_avg"], p["rtt_min"], p["rtt_max"]] if p["rtt_avg"] is not None else None
        recs.append(
            _rec(
                _iso_epoch(p["ts"]),
                loss < cnt,
                {
                    "rtt": rtt,
                    "loss": _v(loss / cnt * 100),
                    "jitter": _v(p.get("jitter_ms")),
                },
                w=cnt,
                lost=loss,
            )
        )
    detail = f"Standort {site.name if site else '–'} · Ziel {check.target}"
    return f"{probe.hostname} → {check.name}", detail, recs, {}, {}


def _src_traceroute(db: Session, item: str, since: datetime, until: datetime):
    host, device_id = _split_device(item)
    runs = (
        db.execute(
            select(Traceroute)
            .where(
                Traceroute.target == host,
                Traceroute.device_id.is_(device_id),
                Traceroute.ts >= since,
                Traceroute.ts <= until,
            )
            .order_by(Traceroute.ts)
        )
        .scalars()
        .all()
    )
    recs = [
        _rec(
            _epoch(r.ts) or 0,
            r.dest_reached,
            {"lat": _v(r.avg_latency_ms), "loss": _v(r.total_loss_pct)},
            r.error or f"{r.total_hops} Hops",
        )
        for r in runs
    ]
    extra_stats: dict = {}
    extra: dict = {}
    if runs:
        ids = [r.id for r in runs]
        sig: dict[int, list] = {i: [] for i in ids}
        last_hops = []
        for chunk_start in range(0, len(ids), 500):
            chunk = ids[chunk_start : chunk_start + 500]
            for h in db.execute(
                select(TracerouteHop)
                .where(TracerouteHop.traceroute_id.in_(chunk))
                .order_by(TracerouteHop.traceroute_id, TracerouteHop.hop_number)
            ).scalars():
                sig[h.traceroute_id].append(h.ip)
                if h.traceroute_id == ids[-1]:
                    last_hops.append(h)
        paths = [tuple(ip for ip in sig[i] if ip) for i in ids]
        extra_stats["path_changes"] = sum(
            1 for a, b in zip(paths, paths[1:], strict=False) if a and b and a != b
        )
        extra_stats["hops"] = " → ".join(h.ip or "*" for h in last_hops) or None
        extra["hops"] = [
            {
                "n": h.hop_number,
                "ip": h.ip or "*",
                "host": h.hostname or "",
                "avg": h.latency_avg_ms,
                "loss": h.loss_pct,
                "where": ", ".join(x for x in (h.city, h.country) if x),
                "asn": " ".join(x for x in (h.asn, h.isp) if x),
            }
            for h in last_hops
        ]
        extra["hops_ts"] = _epoch(runs[-1].ts)
    return _at(db, host, device_id), f"{len(runs)} Durchläufe", recs, extra_stats, extra


def _src_mtu(db: Session, item: str, since: datetime, until: datetime):
    rows = (
        db.execute(
            select(MtuTest)
            .where(MtuTest.target == item, MtuTest.ts >= since, MtuTest.ts <= until)
            .order_by(MtuTest.ts)
        )
        .scalars()
        .all()
    )
    recs = [
        _rec(_epoch(r.ts) or 0, r.ok, {"mtu": _v(r.path_mtu)}, r.error or f"{r.probe_count} Proben")
        for r in rows
    ]
    return item, "Pfad-MTU-Suche (ICMP, Don't Fragment)", recs, {}, {}


def _src_retransmission(db: Session, item: str, since: datetime, until: datetime):
    device_id = _split_device(item)[1]
    rows = (
        db.execute(
            select(RetransmissionTest)
            .where(
                RetransmissionTest.ts >= since,
                RetransmissionTest.ts <= until,
                RetransmissionTest.device_id.is_(device_id),
            )
            .order_by(RetransmissionTest.ts)
        )
        .scalars()
        .all()
    )
    recs = [
        _rec(
            _epoch(r.ts) or 0,
            r.status == "done",
            {
                "rate": _v(r.retransmission_rate_percent),
                "retrans": _v(r.total_retransmissions),
            },
            r.error
            or f"{'aktiv' if r.test_mode == 'active' else 'passiv'}, {r.interface}, "
            f"{r.classification or '–'}",
        )
        for r in rows
    ]
    extra = {"classification": rows[-1].classification if rows else None}
    name = _at(db, "TCP-Retransmissions", device_id)
    return name, "Captures auf der netprobe-Schnittstelle", recs, extra, {}


_COLLECTORS: dict[str, Callable[..., tuple]] = {
    "ping": _src_ping,
    "wan": _src_wan,
    "speedtest": _src_speedtest,
    "iperf": _src_iperf,
    "voip": _src_voip,
    "health": _src_health,
    "wachtl": _src_wachtl,
    "traceroute": _src_traceroute,
    "mtu": _src_mtu,
    "retransmission": _src_retransmission,
}


def collect_source(db: Session, type_: str, id_: str, since: datetime, until: datetime, *args) -> tuple:
    """Datensätze einer Quelle: ``(name, detail, records, extra_stats, extra)``."""
    return _COLLECTORS[type_](db, id_, since, until, *args)


# --------------------------------------------------------------------------- #
# Auswahlliste für die Oberfläche
# --------------------------------------------------------------------------- #


def list_sources(db: Session, since: datetime, until: datetime) -> list[dict]:
    """Je Testart die verfügbaren Quellen samt Anzahl Messwerte im Zeitraum."""
    rng = (since, until)

    def grouped(col_key, ts_col, *extra):
        q = select(col_key, func.count()).where(ts_col >= rng[0], ts_col <= rng[1], *extra).group_by(col_key)
        return dict(db.execute(q).tuples().all())

    out: dict[str, list[dict]] = {k: [] for k in TYPES}
    devices = device_names(db)

    def at(name: str, device_id: int | None) -> dict:
        """Name samt messender Probe (``device`` fehlt bei Messung durch dieses Gerät)."""
        if device_id not in devices:
            return {"name": name}
        return {"name": f"{name} · {devices[device_id]}", "device": devices[device_id]}

    def per_device(model) -> dict[int | None, int]:
        q = select(model.device_id, func.count()).where(model.ts >= since, model.ts <= until)
        counts = dict(db.execute(q.group_by(model.device_id)).tuples().all())
        return {None: counts.get(None, 0), **{d: n for d, n in counts.items() if d in devices}}

    for job in db.execute(select(PingJob).order_by(PingJob.id)).scalars():
        cnt = ping_history.stats(db, job.id, since, until)["count"]
        out["ping"].append(
            {"id": str(job.id), **at(job.name, job.device_id), "detail": job.host, "count": cnt}
        )

    wan_counts = grouped(WanResult.target_id, WanResult.ts)
    for t in db.execute(select(WanTarget).order_by(WanTarget.id)).scalars():
        out["wan"].append(
            {"id": str(t.id), **at(t.name, t.device_id), "detail": t.host, "count": wan_counts.get(t.id, 0)}
        )

    for d, n in per_device(SpeedtestResult).items():
        out["speedtest"].append(
            {
                "id": f"all@{d}" if d else "all",
                **at("Internetanschluss", d),
                "detail": "alle Speedtests",
                "count": n,
            }
        )

    iperf_rows = db.execute(
        select(IperfResult.protocol, IperfResult.host, func.count())
        .where(IperfResult.ts >= since, IperfResult.ts <= until)
        .group_by(IperfResult.protocol, IperfResult.host)
    ).all()
    for proto, host, n in iperf_rows:
        out["iperf"].append(
            {"id": f"{proto}|{host}", "name": f"{host} ({proto.upper()})", "detail": "iperf3", "count": n}
        )

    voip_counts = grouped(VoipTest.server_id, VoipTest.ts)
    for s in db.execute(select(VoipServer).order_by(VoipServer.id)).scalars():
        out["voip"].append(
            {"id": str(s.id), **at(s.name, s.device_id), "detail": s.host, "count": voip_counts.get(s.id, 0)}
        )

    health_counts = grouped(HealthCheckResult.probe_id, HealthCheckResult.ts)
    for p in db.execute(select(HealthProbe).order_by(HealthProbe.id)).scalars():
        out["health"].append(
            {
                "id": str(p.id),
                **at(p.name, p.device_id),
                "detail": f"{p.check_type.upper()} {p.target}",
                "count": health_counts.get(p.id, 0),
            }
        )

    wrows = db.execute(
        select(WachtlSample.probe_id, WachtlSample.check_id, func.sum(WachtlSample.count))
        .where(WachtlSample.bucket_ts >= since, WachtlSample.bucket_ts <= until)
        .group_by(WachtlSample.probe_id, WachtlSample.check_id)
    ).all()
    if wrows:
        probes = {p.id: p for p in db.execute(select(WachtlProbe)).scalars()}
        checks = {c.id: c for c in db.execute(select(WachtlCheck)).scalars()}
        sites = {s.id: s.name for s in db.execute(select(WachtlSite)).scalars()}
        for pid, cid, n in sorted(wrows, key=lambda r: (r[0], r[1])):
            wp, c = probes.get(pid), checks.get(cid)
            if wp is None or c is None:
                continue
            out["wachtl"].append(
                {
                    "id": f"{pid}:{cid}",
                    "name": f"{wp.hostname} → {c.name}",
                    "detail": f"{sites.get(wp.site_id, '–')} · {c.target}",
                    "count": int(n or 0),
                }
            )

    for target, d, n in db.execute(
        select(Traceroute.target, Traceroute.device_id, func.count())
        .where(Traceroute.ts >= since, Traceroute.ts <= until)
        .group_by(Traceroute.target, Traceroute.device_id)
        .order_by(Traceroute.target, Traceroute.device_id)
    ).all():
        key = f"{target}@{d}" if d else target
        out["traceroute"].append({"id": key, **at(target, d), "detail": "Traceroute", "count": n})

    for target, n in db.execute(
        select(MtuTest.target, func.count())
        .where(MtuTest.ts >= since, MtuTest.ts <= until)
        .group_by(MtuTest.target)
        .order_by(MtuTest.target)
    ).all():
        out["mtu"].append({"id": target, "name": target, "detail": "MTU-Test", "count": n})

    for d, n in per_device(RetransmissionTest).items():
        out["retransmission"].append(
            {
                "id": f"all@{d}" if d else "all",
                **at("TCP-Retransmissions", d),
                "detail": "alle Tests",
                "count": n,
            }
        )

    return [{"type": k, "label": TYPES[k].label, "items": v} for k, v in out.items()]


# --------------------------------------------------------------------------- #
# Snapshot
# --------------------------------------------------------------------------- #


def _key(type_: str, id_: str) -> str:
    return f"{type_}:{id_}"


def build_snapshot(db: Session, config: dict, *, report_no: str = "ENTWURF") -> dict:
    """Sammelt alle ausgewählten Daten zu einem JSON-Snapshot (Grundlage für HTML/PDF)."""
    since: datetime = config["start"]
    until: datetime = config["end"]
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    if since >= until:
        raise CustomReportError("Der Beginn des Berichtszeitraums muss vor dem Ende liegen.")
    blocks: list[dict] = config.get("blocks") or []
    overlays: list[dict] = config.get("overlays") or []
    if not blocks and not overlays:
        raise CustomReportError("Bitte mindestens einen Test oder ein Vergleichsdiagramm auswählen.")
    if len(blocks) > MAX_BLOCKS:
        raise CustomReportError(f"Höchstens {MAX_BLOCKS} Tests je Bericht.")
    if len(overlays) > MAX_OVERLAYS:
        raise CustomReportError(f"Höchstens {MAX_OVERLAYS} Vergleichsdiagramme je Bericht.")

    t0, t1 = _epoch(since) or 0.0, _epoch(until) or 0.0
    th = thresholds()

    # Benötigte Quellen + Metriken einsammeln; Farbe je Quelle stabil im ganzen Bericht.
    needed: dict[str, dict] = {}
    order: list[str] = []

    def need(type_: str, id_: str, metrics: list[str], params: dict | None = None) -> str:
        if type_ not in TYPES:
            raise CustomReportError(f"Unbekannte Testart: {type_}")
        spec = TYPES[type_]
        k = _key(type_, id_)
        if k not in needed:
            needed[k] = {"type": type_, "id": id_, "metrics": set(), "params": {}}
            order.append(k)
        for m in metrics:
            if spec.metric(m) is None:
                raise CustomReportError(f"Unbekannte Messgröße '{m}' für {spec.label}.")
            needed[k]["metrics"].add(m)
        if params:
            needed[k]["params"].update(_clean_params(spec, params))
        return k

    clean_overlays = []
    for ov in overlays:
        series = ov.get("series") or []
        if not series:
            continue
        if len(series) > MAX_OVERLAY_SERIES:
            raise CustomReportError(f"Höchstens {MAX_OVERLAY_SERIES} Kurven je Vergleichsdiagramm.")
        units: set[str] = set()
        for s in series:
            m = TYPES[s["type"]].metric(s["metric"]) if s["type"] in TYPES else None
            if m is not None:
                units.add(m.unit)
        if len(units) > 1:
            raise CustomReportError(
                f"Vergleichsdiagramm '{ov.get('title') or 'ohne Titel'}': "
                f"nur Messgrößen mit gleicher Einheit "
                f"lassen sich überlagern ({', '.join(sorted(units))})."
            )
        keys = [need(s["type"], str(s["id"]), [s["metric"]]) for s in series]
        clean_overlays.append(
            {
                "title": (ov.get("title") or "").strip(),
                "individual": bool(ov.get("individual", True)),
                "series": [{"key": k, "metric": s["metric"]} for k, s in zip(keys, series, strict=True)],
            }
        )

    clean_blocks = []
    for b in blocks:
        k = need(b["type"], str(b["id"]), list(b.get("charts") or []), b.get("params") or {})
        spec = TYPES[b["type"]]
        valid_fields = {f.key for f in spec.fields}
        clean_blocks.append(
            {
                "key": k,
                "fields": [f for f in (b.get("fields") or []) if f in valid_fields],
                "charts": [m for m in (b.get("charts") or []) if spec.metric(m)],
                "table": bool(b.get("table")),
                "outages": bool(b.get("outages", True)) and b["type"] in OUTAGE_TYPES,
                "findings": bool(b.get("findings", True)),
                "hops": bool(b.get("hops", True)) and b["type"] == "traceroute",
                "comment": (b.get("comment") or "").strip()[:4000],
            }
        )

    sources: dict[str, dict] = {}
    for i, k in enumerate(order):
        n = needed[k]
        spec = TYPES[n["type"]]
        collector = _COLLECTORS[n["type"]]
        if n["type"] == "speedtest":
            name, detail, recs, extra_stats, extra = collector(db, n["id"], since, until, n["params"])
        else:
            name, detail, recs, extra_stats, extra = collector(db, n["id"], since, until)
        stats = compute_stats(spec, recs)
        stats.update(extra_stats)
        outages = detect_outages(spec, recs) if n["type"] in OUTAGE_TYPES else []
        if n["type"] in OUTAGE_TYPES:
            stats["outages"] = len(outages)
            stats["outage_s"] = round(sum(o["duration_s"] for o in outages), 1)
        series = {
            m: merge_buckets([[r["t"], *r["v"][m]] for r in recs if m in r["v"]], t0, t1, CHART_POINTS)
            for m in sorted(n["metrics"])
        }
        prof, src_th = profile_thresholds(th, n["type"], n["params"], detail)
        sources[k] = {
            "profile": prof,
            "th": src_th,
            "type": n["type"],
            "id": n["id"],
            "type_label": spec.label,
            "name": name,
            "detail": detail,
            "color": color(i),
            "params": n["params"],
            "stats": stats,
            "series": series,
            "outages": [
                {
                    "from": o["from"],
                    "until": o["until"],
                    "duration_s": round(o["duration_s"], 1),
                    "n": o["n"],
                    "note": o.get("note") or "",
                }
                for o in outages[:200]
            ],
            "outages_total": len(outages),
            "extra": extra,
            "_records": recs,
        }

    findings: list[dict] = []
    block_by_key = {b["key"]: b for b in clean_blocks}
    for k, src in sources.items():
        blk = block_by_key.get(k)
        if blk is not None and not blk["findings"]:
            src["findings"] = []
            continue
        fs = evaluate(src["type"], src["name"], src["stats"], src["outages"], src["th"], src["params"])
        for f in fs:
            f["source"] = k
        src["findings"] = fs
        findings.extend(fs)
    findings.sort(key=lambda f: -SEVERITY_ORDER[f["severity"]])

    for b in clean_blocks:
        src = sources[b["key"]]
        if b["table"]:
            mins = {
                m: 0.9 * float(src["params"][f"expected_{m}"])
                for m in ("down", "up")
                if src["type"] == "speedtest" and src["params"].get(f"expected_{m}")
            }
            src["table"] = build_table(TYPES[src["type"]], src["_records"], t0, t1, minimums=mins)
    for src in sources.values():
        src.pop("_records", None)

    has_data = any(s["stats"].get("count") for s in sources.values())
    return {
        "version": 2,
        "kind": "custom",
        "report_no": report_no,
        "generated": utcnow().isoformat(),
        "netprobe_version": __version__,
        "period": {"start": t0, "end": t1},
        "profile": get_profile(db),
        "meta": {
            "title": (config.get("title") or "Prüfbericht Netzwerkqualität").strip()[:200],
            "customer": (config.get("customer") or "").strip()[:200],
            "location": (config.get("location") or "").strip()[:200],
            "reference": (config.get("reference") or "").strip()[:200],
            "tester": (config.get("tester") or "").strip()[:200],
            "conclusion": (config.get("conclusion") or "").strip()[:8000],
            "notes": (config.get("notes") or "").strip()[:8000],
        },
        "options": {
            "summary": bool(config.get("show_summary", True)),
            "findings": bool(config.get("show_findings", True)),
            "method": bool(config.get("show_method", True)),
            "signature": bool(config.get("show_signature", True)),
        },
        "thresholds": th,
        "sources": sources,
        "blocks": clean_blocks,
        "overlays": clean_overlays,
        "findings": findings,
        "verdict": overall(findings, has_data),
    }


# --------------------------------------------------------------------------- #
# Erzeugen + Kontrolle
# --------------------------------------------------------------------------- #


def canonical(snapshot: dict) -> str:
    return json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str | None:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _config_for_storage(config: dict) -> dict:
    out = dict(config)
    for k in ("start", "end"):
        v = out.get(k)
        if isinstance(v, datetime):
            out[k] = (v if v.tzinfo else v.replace(tzinfo=UTC)).astimezone(UTC).isoformat()
    return out


def preview_html(db: Session, config: dict) -> tuple[str, dict]:
    from app.services.customer_report_html import render

    snap = build_snapshot(db, config)
    return render(snap, sha256=None, draft=True), snap


def generate(db: Session, config: dict) -> Report:
    from app.services.customer_report_html import render

    snap = build_snapshot(db, config)
    meta = snap["meta"]
    report = Report(
        title=meta["title"],
        kind="custom",
        customer=meta["customer"],
        location=meta["location"],
        notes=meta["notes"] or None,
        sections="[]",
        data_json="{}",
        config_json=json.dumps(_config_for_storage(config), ensure_ascii=False),
        period_start=config["start"],
        period_end=config["end"],
        has_pdf=False,
    )
    return finalize(db, report, snap, render)


def finalize(db: Session, report: Report, snap: dict, render: Callable[..., str]) -> Report:
    """Nummer vergeben, Snapshot samt Prüfsumme speichern, HTML und (wenn möglich) PDF schreiben."""
    from app.services.report_service import pdf_from_html, report_paths

    db.add(report)
    db.flush()

    year = to_local(utcnow()).year
    report.report_no = f"NP-{year}-{report.id:04d}"
    snap["report_no"] = report.report_no
    data = canonical(snap)
    report.data_json = data
    report.sha256 = sha256_text(data)

    html_str = render(snap, sha256=report.sha256, draft=False)
    settings.reports_dir.mkdir(parents=True, exist_ok=True)
    html_path, pdf_path = report_paths(report.id)
    html_path.write_text(html_str, encoding="utf-8")
    report.html_sha256 = sha256_file(html_path)

    err = pdf_from_html(html_str, pdf_path)
    report.has_pdf = err is None
    report.error = err
    db.commit()
    db.refresh(report)
    log.info("Bericht %s (%s) erstellt (pdf=%s)", report.id, report.report_no, report.has_pdf)
    return report


def verify(report: Report) -> dict:
    """Kontrolle: Prüfsummen von Messdaten und HTML-Datei nachrechnen."""
    from app.services.report_service import report_paths

    html_path, pdf_path = report_paths(report.id)
    data_hash = sha256_text(report.data_json or "")
    html_hash = sha256_file(html_path)
    data_ok = bool(report.sha256) and data_hash == report.sha256
    html_ok = bool(report.html_sha256) and html_hash == report.html_sha256
    return {
        "report_id": report.id,
        "report_no": report.report_no,
        "sha256": report.sha256,
        "computed_sha256": data_hash,
        "data_ok": data_ok,
        "html_sha256": report.html_sha256,
        "computed_html_sha256": html_hash,
        "html_ok": html_ok,
        "pdf_present": pdf_path.exists(),
        "ok": data_ok and html_ok,
    }

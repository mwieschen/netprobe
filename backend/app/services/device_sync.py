"""Ziele und Messwerte zwischen Master und Probes abgleichen.

Beim Master trägt jedes Ziel das messende Gerät in ``device_id`` (``None`` = der Master selbst). Die
Probe holt sich ihre Ziele, legt sie bei sich an (``master_id`` = ID beim Master) und misst sie mit den
normalen Diensten. Ihre Ergebnisse liefert sie nach; der Master speichert sie in denselben Tabellen
wie eigene, deshalb funktionieren Diagramme, Berichte und Aufbewahrung ohne Sonderfälle.

Abgeglichen wird je Ziel über den Zeitstempel des letzten Werts beim Master. Dadurch gehen bei
Verbindungsausfällen keine Werte verloren, und doppelt gelieferte werden erkannt.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    Field,
    TypeAdapter,
    ValidationError,
    create_model,
)
from sqlalchemy import Boolean, Float, Integer, String, Text, delete, func, select, update
from sqlalchemy.orm import Session

from app import __version__
from app.core.logging import get_logger
from app.core.timeutils import utcnow
from app.db.base import UTCDateTime
from app.db.session import session_scope
from app.models.health_check import HealthCheckResult, HealthProbe
from app.models.ping import PingJob, PingSample
from app.models.remote_probe import RemoteProbe
from app.models.retransmission import RetransmissionTarget, RetransmissionTest, RetransmissionTimelinePoint
from app.models.speedtest import SpeedtestResult
from app.models.traceroute import Traceroute, TracerouteHop, TracerouteTarget
from app.models.voip import VoipServer, VoipTest
from app.models.wan import WanResult, WanTarget
from app.schemas.schemas import (
    HealthProbeBase,
    PingJobBase,
    TracerouteTargetBase,
    VoipPortResult,
    VoipServerBase,
    WanTargetBase,
)
from app.services import kvstore, runtime_settings
from app.services.events import ping_broker
from app.services.ping_manager import ping_manager
from app.workers.scheduler import scheduler_service

log = get_logger("netprobe.devices")

MAX_ROWS = 3000
MAX_TARGETS = 1000
_LIVE_S = 60

_Scalar = str | int | Annotated[float, Field(allow_inf_nan=False)] | bool | None
# Verschachtelung begrenzt, damit gespeicherte Werte immer wieder ausgebbar sind
_Flat = _Scalar | list[_Scalar] | dict[str, _Scalar | list[_Scalar]]


class _PingConfig(PingJobBase):
    status: Literal["running", "paused", "stopped"] = "running"


@dataclass(frozen=True)
class Kind:
    label: str
    result: Any
    # Höchstzahl Ergebnisse je Ziel und Lieferung
    batch: int
    target: Any = None
    # Spalte im Ergebnis, die auf das Ziel zeigt
    fk: str = ""
    schema: type[BaseModel] | None = None
    children: tuple[tuple[str, Any], ...] = ()


KINDS: dict[str, Kind] = {
    "ping": Kind("Dauerping", PingSample, 2000, PingJob, "job_id", _PingConfig),
    "wan": Kind("WAN-Test", WanResult, 500, WanTarget, "target_id", WanTargetBase),
    "voip": Kind("VoIP / 3CX", VoipTest, 50, VoipServer, "server_id", VoipServerBase),
    "traceroute": Kind(
        "Traceroute",
        Traceroute,
        50,
        TracerouteTarget,
        "target_id",
        TracerouteTargetBase,
        (("hops", TracerouteHop),),
    ),
    "health": Kind("System Health", HealthCheckResult, 200, HealthProbe, "probe_id", HealthProbeBase),
    # Ohne Ziel: je Gerät
    "speedtest": Kind("Speedtest", SpeedtestResult, 200),
    "retransmission": Kind(
        "Retransmission-Monitoring",
        RetransmissionTest,
        10,
        children=(("targets", RetransmissionTarget), ("timeline", RetransmissionTimelinePoint)),
    ),
}
TARGET_KINDS = tuple(k for k, v in KINDS.items() if v.target is not None)
DEVICE_KINDS = tuple(k for k in KINDS if k not in TARGET_KINDS)


# --------------------------------------------------------------------------- #
# Zeilen ↔ JSON (die Prüfmodelle entstehen aus den Tabellenspalten)
# --------------------------------------------------------------------------- #


# Aufbau der JSON-Spalten. Was hier fehlt, wird nicht übertragen: Die Mitschnitt-Analysen
# (sip/codec/rtp) bleiben wie der Mitschnitt selbst auf der Probe.
_JSON_COLUMNS: dict[str, TypeAdapter] = {
    "webrtc_results_json": TypeAdapter(Annotated[list[VoipPortResult], Field(max_length=100)]),
    "target_ips": TypeAdapter(Annotated[list[dict[str, _Scalar]], Field(max_length=100)]),
    "details_json": TypeAdapter(dict[str, _Flat | list[_Flat] | dict[str, _Flat]]),
}


def _json_text(shape: TypeAdapter) -> Any:
    def check(v: str) -> str:
        shape.validate_json(v)
        return v

    return Annotated[str, Field(max_length=200_000), AfterValidator(check)]


def _columns(k: Kind, model: Any) -> list:
    skip = {"id", "device_id", "capture_path", k.fk}
    return [
        c
        for c in model.__table__.columns
        if c.name not in skip
        and not c.foreign_keys
        and (c.name in _JSON_COLUMNS or not c.name.endswith("_json"))
    ]


def _field(col: Any) -> tuple[Any, Any]:
    kind: Any
    if col.name in _JSON_COLUMNS:
        kind = _json_text(_JSON_COLUMNS[col.name])
    elif isinstance(col.type, UTCDateTime):
        kind = AwareDatetime
    elif isinstance(col.type, Boolean):
        kind = bool
    elif isinstance(col.type, Integer):
        kind = Annotated[int, Field(ge=-(2**53), le=2**53)]
    elif isinstance(col.type, Float):
        kind = Annotated[float, Field(allow_inf_nan=False)]
    elif isinstance(col.type, Text):
        kind = Annotated[str, Field(max_length=20_000)]
    else:
        assert isinstance(col.type, String)
        kind = Annotated[str, Field(max_length=col.type.length)]
    return (kind | None, None) if col.nullable else (kind, ...)


def _row_model(name: str, k: Kind) -> type[BaseModel]:
    fields: dict[str, Any] = {c.name: _field(c) for c in _columns(k, k.result)}
    for attr, child in k.children:
        child_fields: dict[str, Any] = {c.name: _field(c) for c in _columns(k, child)}
        sub: Any = create_model(f"{name}_{attr}", **child_fields)
        fields[attr] = (Annotated[list[sub], Field(max_length=5000)], Field(default_factory=list))
    return create_model(f"{name}_row", **fields)


_ROWS = {name: _row_model(name, k) for name, k in KINDS.items()}


def _plain(k: Kind, row: Any, model: Any) -> dict:
    out = {c.name: getattr(row, c.name) for c in _columns(k, model)}
    return {n: v.isoformat() if isinstance(v, datetime) else v for n, v in out.items()}


def dump_row(k: Kind, row: Any) -> dict:
    out = _plain(k, row, k.result)
    for attr, child in k.children:
        out[attr] = [_plain(k, c, child) for c in getattr(row, attr)]
    return out


# --------------------------------------------------------------------------- #
# Konfiguration eines Ziels
# --------------------------------------------------------------------------- #


def config_of(kind: str, row: Any) -> dict:
    """Vollständige Einstellungen eines Ziels (ohne ID und Gerät)."""
    schema = KINDS[kind].schema
    assert schema is not None
    data = {f: getattr(row, f) for f in schema.model_fields if f != "params"}
    if kind == "health":
        data["params"] = json.loads(row.params_json or "{}")
    return schema.model_validate(data).model_dump()


def _assign(row: Any, config: dict) -> None:
    for key, value in config.items():
        if key == "params":
            row.params_json = json.dumps(value)
        else:
            setattr(row, key, value)


def is_enabled(kind: str, row: Any) -> bool:
    return row.status == "running" if kind == "ping" else row.enabled


def set_enabled(kind: str, row: Any, enabled: bool) -> None:
    if kind == "ping":
        row.status = "running" if enabled else "stopped"
    else:
        row.enabled = enabled


def activate(changed: dict[str, set[int]]) -> None:
    """Hintergrundmessungen nach einer Änderung neu aufsetzen (Ziel-IDs je Testart)."""
    # Nicht gestartet (CLI): dort laufen keine Messungen.
    if not scheduler_service.scheduler.running:
        return
    sync = {
        "wan": scheduler_service.sync_wan_jobs,
        "voip": scheduler_service.sync_voip_jobs,
        "traceroute": scheduler_service.sync_traceroute_jobs,
        "health": scheduler_service.sync_health_jobs,
    }
    for kind, ids in changed.items():
        if ids and kind in sync:
            sync[kind]()
    with session_scope() as db:
        for job_id in changed.get("ping", ()):
            ping_manager.stop(job_id)
            job = db.get(PingJob, job_id)
            if job is not None and job.status == "running":
                ping_manager.start(job)


# --------------------------------------------------------------------------- #
# Master: Ziele ausgeben, Ergebnisse annehmen
# --------------------------------------------------------------------------- #


def device_names(db: Session) -> dict[int | None, str]:
    return {p.id: p.name for p in db.execute(select(RemoteProbe)).scalars()}


def targets_for(db: Session, device_id: int) -> dict:
    """Ziele einer Probe → ``{"rev", "items"}``."""
    items = []
    for kind in TARGET_KINDS:
        model = KINDS[kind].target
        for row in db.execute(select(model).where(model.device_id == device_id).order_by(model.id)).scalars():
            try:
                items.append({"kind": kind, "id": row.id, "config": config_of(kind, row)})
            except ValueError as exc:
                log.warning("Ziel %s:%s nicht verteilbar: %s", kind, row.id, exc)
    return {"rev": runtime_settings.revision(items), "items": items}


def _last_ts(db: Session, k: Kind, device_id: int, target_id: int | None) -> datetime | None:
    own = k.result.device_id == device_id if target_id is None else getattr(k.result, k.fk) == target_id
    return db.execute(select(func.max(k.result.ts)).where(own)).scalar()


def cursors(db: Session, device_id: int) -> dict[str, str]:
    """Zeitstempel des letzten gespeicherten Werts je Ziel dieser Probe."""
    keys: list[tuple[str, int | None]] = [(kind, None) for kind in DEVICE_KINDS]
    for kind in TARGET_KINDS:
        model = KINDS[kind].target
        ids = db.execute(select(model.id).where(model.device_id == device_id)).scalars()
        keys += [(kind, i) for i in ids]
    out = {}
    for kind, tid in keys:
        ts = _last_ts(db, KINDS[kind], device_id, tid)
        if ts is not None:
            out[f"{kind}:{tid or ''}"] = ts.isoformat()
    return out


def ingest(db: Session, device_id: int, kind: str, target_id: int | None, rows: list[dict]) -> int:
    """Speichert gelieferte Werte → Anzahl neuer Zeilen. Unbrauchbare und bekannte werden verworfen."""
    k = KINDS[kind]
    if k.target is not None:
        target = db.get(k.target, target_id) if target_id is not None else None
        # Inzwischen gelöscht oder nicht dieser Probe zugeordnet
        if target is None or target.device_id != device_id:
            return 0
    else:
        target_id = None
    last = _last_ts(db, k, device_id, target_id)
    latest_allowed = utcnow() + timedelta(days=1)
    added = []
    bad = 0
    for raw in rows:
        try:
            data = _ROWS[kind].model_validate(raw).model_dump()
        except ValidationError:
            bad += 1
            continue
        if data["ts"] > latest_allowed or (last is not None and data["ts"] <= last):
            continue
        for attr, child in k.children:
            data[attr] = [child(**c) for c in data[attr]]
        if k.fk:
            data[k.fk] = target_id
        if hasattr(k.result, "device_id"):
            data["device_id"] = device_id
        added.append(k.result(**data))
    db.add_all(added)
    if bad:
        log.warning("Probe %s: %d unbrauchbare Werte (%s) verworfen", device_id, bad, kind)
    return len(added)


def publish_pings(target_id: int, rows: list[dict]) -> None:
    """Frische, bereits gespeicherte Werte an offene Diagramme weitergeben."""
    loop = ping_manager.loop
    if loop is None or not loop.is_running():
        return
    since = utcnow() - timedelta(seconds=_LIVE_S)
    fresh = []
    for raw in rows[-_LIVE_S:]:
        try:
            row: Any = _ROWS["ping"].model_validate(raw)
        except ValidationError:
            continue
        if row.ts >= since:
            fresh.append({"job_id": target_id, "ts": row.ts.isoformat(), "rtt_ms": row.rtt_ms, "ok": row.ok})

    async def send() -> None:
        for event in fresh:
            await ping_broker.publish("ping", event)

    if fresh:
        asyncio.run_coroutine_threadsafe(send(), loop)


def forget_device(db: Session, p: RemoteProbe) -> None:
    """Vor dem Entfernen einer Probe: Ihre Ziele bleiben mit Verlauf abgeschaltet beim Master."""
    for kind in TARGET_KINDS:
        model = KINDS[kind].target
        for row in db.execute(select(model).where(model.device_id == p.id)).scalars():
            row.device_id = None
            row.name = f"{row.name} · {p.name}"[:128]
            set_enabled(kind, row, False)
    db.execute(update(Traceroute).where(Traceroute.device_id == p.id).values(device_id=None))
    for kind in DEVICE_KINDS:
        result = KINDS[kind].result
        db.execute(delete(result).where(result.device_id == p.id))


# --------------------------------------------------------------------------- #
# Master: Übersicht „welches Gerät misst was“
# --------------------------------------------------------------------------- #


def _group_key(kind: str, row: Any) -> str:
    try:
        config = config_of(kind, row)
    except ValueError:
        return f"{kind}:{row.id}"
    config.pop("enabled", None)
    config.pop("status", None)
    return json.dumps([kind, config], sort_keys=True)


def matrix(db: Session) -> list[dict]:
    """Gleiche Ziele verschiedener Geräte in einer Zeile; ``devices``: Geräte-ID (0 = Master) → Ziel."""
    rows: dict[str, dict] = {}
    values = runtime_settings.values(db)
    probes = list(db.execute(select(RemoteProbe)).scalars())
    for kind, column, interval in (
        ("speedtest", "speedtest_enabled", "speedtest_interval_min"),
        ("retransmission", "retrans_enabled", "retrans_scheduled_interval_min"),
    ):
        devices = {0: {"id": None, "enabled": values[column]}}
        devices |= {p.id: {"id": None, "enabled": getattr(p, column)} for p in probes}
        rows[kind] = {
            "kind": kind,
            "name": KINDS[kind].label,
            "target": "",
            "interval_s": values[interval] * 60,
            "devices": devices,
        }
    for kind in TARGET_KINDS:
        model = KINDS[kind].target
        for row in db.execute(select(model).where(model.master_id.is_(None)).order_by(model.id)).scalars():
            entry = rows.setdefault(
                _group_key(kind, row),
                {
                    "kind": kind,
                    "name": row.name,
                    "target": f"{row.check_type.upper()} {row.target}" if kind == "health" else row.host,
                    "interval_s": int(row.interval_s),
                    "devices": {},
                },
            )
            entry["devices"].setdefault(row.device_id or 0, {"id": row.id, "enabled": is_enabled(kind, row)})
    return list(rows.values())


def assign(db: Session, kind: str, source: Any, device_id: int, enabled: bool) -> int | None:
    """Gerät für ein Ziel ein- oder ausschalten → betroffene Ziel-ID. Ausschalten behält den Verlauf."""
    model = KINDS[kind].target
    key, wanted = _group_key(kind, source), device_id or None
    # Vom Master vorgegebene Kopien (dieses Gerät ist selbst Probe) gehören nicht dazu.
    own = select(model).where(model.device_id.is_(wanted), model.master_id.is_(None)).order_by(model.id)
    candidates = db.execute(own).scalars()
    row = next((r for r in candidates if _group_key(kind, r) == key), None)
    if row is None:
        if not enabled:
            return None
        row = model(device_id=wanted)
        _assign(row, config_of(kind, source))
        db.add(row)
    set_enabled(kind, row, enabled)
    db.flush()
    return row.id


# --------------------------------------------------------------------------- #
# Probe: Ziele übernehmen, Ergebnisse abliefern
# --------------------------------------------------------------------------- #


class _Item(BaseModel):
    kind: Literal["ping", "wan", "voip", "traceroute", "health"]
    id: Annotated[int, Field(ge=1, le=2**31)]
    config: dict


class _Items(BaseModel):
    items: Annotated[list[_Item], Field(max_length=MAX_TARGETS)]


def applied_revision(db: Session) -> str:
    stored = kvstore.get_value(db, runtime_settings.KV_TARGETS, None)
    linked = kvstore.get_value(db, runtime_settings.KV_LINK, None)
    return stored["rev"] if linked and stored and stored.get("version") == __version__ else ""


def store_targets(db: Session, link: dict, rev: str, items: Any) -> dict[str, set[int]]:
    """Gleicht die Ziele des Masters ab → geänderte Ziele je Testart. Eigene Ziele bleiben unberührt."""
    wanted: dict[str, dict[int, dict]] = {k: {} for k in TARGET_KINDS}
    for i in _Items.model_validate({"items": items}).items:
        schema = KINDS[i.kind].schema
        assert schema is not None
        wanted[i.kind][i.id] = schema.model_validate(i.config).model_dump()
    changed: dict[str, set[int]] = {k: set() for k in TARGET_KINDS}
    with runtime_settings.link_lock:
        current = kvstore.get_value(db, runtime_settings.KV_LINK, None)
        if not current or current["since"] != link["since"]:
            return changed
        for kind in TARGET_KINDS:
            model = KINDS[kind].target
            have = {
                r.master_id: r
                for r in db.execute(select(model).where(model.master_id.is_not(None))).scalars()
            }
            for master_id, row in have.items():
                if master_id not in wanted[kind]:
                    changed[kind].add(row.id)
                    db.delete(row)
            for master_id, config in wanted[kind].items():
                row = have.get(master_id)
                if row is None:
                    row = model(master_id=master_id)
                    db.add(row)
                elif config_of(kind, row) == config:
                    continue
                _assign(row, config)
                db.flush()
                changed[kind].add(row.id)
        kvstore.set_value(db, runtime_settings.KV_TARGETS, {"rev": rev, "version": __version__})
        db.commit()
    return changed


def release_targets(db: Session) -> dict[str, set[int]]:
    """Nach dem Trennen: Ziele des Masters bleiben abgeschaltet als eigene erhalten."""
    changed: dict[str, set[int]] = {}
    for kind in TARGET_KINDS:
        model = KINDS[kind].target
        rows = list(db.execute(select(model).where(model.master_id.is_not(None))).scalars())
        for row in rows:
            row.master_id = None
            set_enabled(kind, row, False)
        changed[kind] = {r.id for r in rows}
    db.commit()
    return changed


def _sources(db: Session) -> Iterator[tuple[str, int | None, Any]]:
    for kind in DEVICE_KINDS:
        yield kind, None, KINDS[kind].result.device_id.is_(None)
    for kind in TARGET_KINDS:
        k = KINDS[kind]
        for row in db.execute(select(k.target).where(k.target.master_id.is_not(None))).scalars():
            yield kind, row.master_id, getattr(k.result, k.fk) == row.id


def outgoing(db: Session, known: dict[str, str], since: datetime) -> tuple[list[dict], dict[str, str], bool]:
    """Noch nicht gelieferte Werte → (Pakete, Zeitstempel nach erfolgreicher Lieferung, gibt es mehr?)."""
    items: list[dict] = []
    after: dict[str, str] = {}
    more = False
    total = 0
    for kind, master_id, where in _sources(db):
        if total >= MAX_ROWS:
            return items, after, True
        k, key = KINDS[kind], f"{kind}:{master_id or ''}"
        limit = min(k.batch, MAX_ROWS - total)
        start = datetime.fromisoformat(known[key]) if key in known else since
        q = select(k.result).where(where, k.result.ts > start).order_by(k.result.ts).limit(limit)
        rows = list(db.execute(q).scalars())
        more |= len(rows) == limit
        if kind == "retransmission":
            # Laufende Tests abwarten, durch einen Absturz hängen gebliebene aber nicht ewig
            stale = utcnow() - timedelta(hours=2)
            stop = next((i for i, r in enumerate(rows) if r.status == "running" and r.ts > stale), None)
            rows = rows if stop is None else rows[:stop]
        if not rows:
            continue
        total += len(rows)
        items.append({"kind": kind, "id": master_id, "rows": [dump_row(k, r) for r in rows]})
        after[key] = rows[-1].ts.isoformat()
    return items, after, more

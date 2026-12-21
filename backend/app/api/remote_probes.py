"""Probes: Verwaltung beim Master, Kopplung dieses Geräts und die Schnittstelle für die Probes selbst."""

from __future__ import annotations

import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import client_ip, get_current_user, require_admin
from app.api.devices import ensure_own
from app.api.settings_api import ensure_unmanaged
from app.core.security import RateLimiter
from app.core.timeutils import utcnow
from app.db.session import get_db
from app.models.remote_probe import RemoteProbe
from app.models.user import User
from app.schemas.schemas import (
    DeviceAssignRequest,
    ProbeJoinRequest,
    RemoteProbeCodeOut,
    RemoteProbeCodeRequest,
    RemoteProbeCreate,
    RemoteProbeIn,
    RemoteProbeOut,
)
from app.services import (
    audit,
    device_sync,
    kvstore,
    probe_agent,
    probe_hub,
    probe_link,
    runtime_settings,
)
from app.workers.scheduler import scheduler_service

router = APIRouter(prefix="/api/remote-probes", tags=["remote-probes"])
# Wird von den Probes aufgerufen (Token statt Sitzungs-Cookie)
agent_router = APIRouter(prefix=probe_link.API, tags=["remote-probes"])

_limiter = RateLimiter(20, 300)


def _out(db: Session, p: RemoteProbe) -> RemoteProbeOut:
    return RemoteProbeOut(
        id=p.id,
        name=p.name,
        location=p.location,
        kind=p.kind,
        status=p.status,
        online=probe_hub.is_online(p),
        last_seen=p.last_seen,
        last_ip=p.last_ip,
        hostname=p.hostname,
        version=p.version,
        code_expires=p.enroll_expires,
        settings_state=probe_hub.settings_state(db, p),
        speedtest_enabled=p.speedtest_enabled,
        retrans_enabled=p.retrans_enabled,
    )


def _get(db: Session, probe_id: int) -> RemoteProbe:
    p = db.get(RemoteProbe, probe_id)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Probe nicht gefunden")
    return p


def _code(p: RemoteProbe, address: str) -> str:
    try:
        return probe_hub.new_code(p, address)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except probe_hub.ProbeError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


def _flush(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Eine Probe mit diesem Namen gibt es schon.") from exc


# --------------------------------------------------------------------------- #
# Dieses Gerät als Probe (vor den /{probe_id}-Routen)
# --------------------------------------------------------------------------- #


@router.get("/link")
def link_status(db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict:
    return probe_agent.status(db)


@router.post("/link")
def link_join(
    payload: ProbeJoinRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> dict:
    """Kopplungscode des Masters einlösen; danach misst dieses Gerät auf Kommando des Masters mit."""
    try:
        out = probe_agent.join(db, payload.code)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except probe_link.LinkError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    audit.record(
        db, "probe_join", user_id=user.id, username=user.username, detail=out["master"], ip=client_ip(request)
    )
    db.commit()
    return out


@router.delete("/link", status_code=status.HTTP_204_NO_CONTENT)
def link_leave(db: Session = Depends(get_db), user: User = Depends(require_admin)) -> None:
    probe_agent.leave(db)
    audit.record(db, "probe_leave", user_id=user.id, username=user.username)
    db.commit()


# --------------------------------------------------------------------------- #
# Verwaltung beim Master
# --------------------------------------------------------------------------- #


@router.get("", response_model=list[RemoteProbeOut])
def list_probes(db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> list[RemoteProbeOut]:
    return [_out(db, p) for p in db.execute(select(RemoteProbe).order_by(RemoteProbe.name)).scalars()]


@router.post("", response_model=RemoteProbeCodeOut, status_code=status.HTTP_201_CREATED)
def create_probe(
    payload: RemoteProbeCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> RemoteProbeCodeOut:
    if (db.scalar(select(func.count(RemoteProbe.id))) or 0) >= probe_hub.MAX_PROBES:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Höchstens {probe_hub.MAX_PROBES} Probes möglich.")
    now = runtime_settings.values(db)
    p = RemoteProbe(
        name=payload.name,
        location=payload.location.strip(),
        kind=payload.kind,
        # Im gleichen Netz misst der Master den Anschluss schon; gleichzeitige Tests stören sich.
        speedtest_enabled=payload.kind == "remote" and now["speedtest_enabled"],
        retrans_enabled=now["retrans_enabled"],
    )
    code = _code(p, payload.address)
    db.add(p)
    _flush(db)
    audit.record(
        db, "probe_create", user_id=user.id, username=user.username, detail=p.name, ip=client_ip(request)
    )
    db.commit()
    return RemoteProbeCodeOut(probe=_out(db, p), code=code)


@router.get("/matrix")
def get_matrix(db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> list[dict]:
    """Welches Gerät misst was: je Zeile ein Ziel mit seinen Geräten (0 = dieses Gerät)."""
    return device_sync.matrix(db)


@router.put("/matrix")
def set_matrix(
    payload: DeviceAssignRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> list[dict]:
    """Ein Gerät für ein Ziel oder eine geplante Messung ein- oder ausschalten."""
    if payload.device:
        _get(db, payload.device)
    changed: dict[str, set[int]] = {}
    if payload.kind in device_sync.DEVICE_KINDS:
        column = "speedtest_enabled" if payload.kind == "speedtest" else "retrans_enabled"
        if payload.device:
            setattr(_get(db, payload.device), column, payload.enabled)
        else:
            ensure_unmanaged(db)
            kvstore.set_value(db, column, payload.enabled)
    else:
        if payload.id is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Ziel fehlt")
        source = db.get(device_sync.KINDS[payload.kind].target, payload.id)
        if source is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Ziel nicht gefunden")
        ensure_own(source)
        row_id = device_sync.assign(db, payload.kind, source, payload.device, payload.enabled)
        if row_id is not None and not payload.device:
            changed[payload.kind] = {row_id}
    audit.record(
        db,
        "probe_assign",
        user_id=user.id,
        username=user.username,
        detail=f"{payload.kind}:{payload.id or '-'} device={payload.device} an={payload.enabled}",
        ip=client_ip(request),
    )
    db.commit()
    device_sync.activate(changed)
    scheduler_service.reload_settings()
    return device_sync.matrix(db)


@router.put("/{probe_id}", response_model=RemoteProbeOut)
def update_probe(
    probe_id: int, payload: RemoteProbeIn, db: Session = Depends(get_db), user: User = Depends(require_admin)
) -> RemoteProbeOut:
    p = _get(db, probe_id)
    p.name, p.location, p.kind = payload.name, payload.location.strip(), payload.kind
    _flush(db)
    audit.record(db, "probe_update", user_id=user.id, username=user.username, detail=p.name)
    db.commit()
    return _out(db, p)


@router.post("/{probe_id}/code", response_model=RemoteProbeCodeOut)
def renew_code(
    probe_id: int,
    payload: RemoteProbeCodeRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> RemoteProbeCodeOut:
    """Neuer Kopplungscode, z. B. nach Neuinstallation der Probe."""
    p = _get(db, probe_id)
    code = _code(p, payload.address)
    audit.record(db, "probe_code", user_id=user.id, username=user.username, detail=p.name)
    db.commit()
    return RemoteProbeCodeOut(probe=_out(db, p), code=code)


@router.delete("/{probe_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_probe(probe_id: int, db: Session = Depends(get_db), user: User = Depends(require_admin)) -> None:
    p = _get(db, probe_id)
    device_sync.forget_device(db, p)
    db.delete(p)
    probe_hub.hub.settings_rev.pop(probe_id, None)
    probe_hub.hub.targets_rev.pop(probe_id, None)
    audit.record(db, "probe_delete", user_id=user.id, username=user.username, detail=p.name)
    db.commit()


# --------------------------------------------------------------------------- #
# Schnittstelle für die Probes
# --------------------------------------------------------------------------- #


class _Identity(BaseModel):
    hostname: str = Field(default="", max_length=100)
    version: str = Field(default="", max_length=32)
    addresses: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=20)


class _Enroll(_Identity):
    token: str = Field(min_length=20, max_length=100)


class _Poll(_Identity):
    # Übernommener Stand der Einstellungen; fehlt bei Probes vor 1.7.0
    settings_rev: str | None = Field(default=None, max_length=64)
    # Übernommener Stand der Ziele; fehlt bei Probes vor 1.8.0
    targets_rev: str | None = Field(default=None, max_length=64)
    active: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=10)


class _Result(BaseModel):
    result: dict | None = None
    error: str | None = Field(default=None, max_length=1000)


def _seen(p: RemoteProbe, ident: _Identity, ip: str) -> None:
    p.last_seen, p.last_ip = utcnow(), ip[:64]
    p.hostname, p.version = ident.hostname, ident.version
    p.addresses_json = json.dumps(ident.addresses)


def current_probe(request: Request, db: Session = Depends(get_db)) -> RemoteProbe:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    p = probe_hub.authenticate(db, token.strip()) if scheme == "Bearer" else None
    if p is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Zugang der Probe ungültig")
    return p


@agent_router.post("/enroll", include_in_schema=False)
def enroll(payload: _Enroll, request: Request, db: Session = Depends(get_db)) -> dict:
    ip = client_ip(request)
    if not _limiter.check(ip):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Zu viele Versuche, bitte später erneut.")
    done = probe_hub.enroll(db, payload.token)
    if done is None:
        _limiter.hit(ip)
        # Bewusst nicht 401: das bedeutet für eine gekoppelte Probe „Zugang gelöscht“.
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Kopplungscode unbekannt, abgelaufen oder schon benutzt."
        )
    p, token = done
    _seen(p, payload, ip)
    audit.record(db, "probe_enroll", username=p.name, detail=payload.hostname, ip=ip)
    db.commit()
    return {"token": token, "name": p.name}


@agent_router.post("/poll", include_in_schema=False)
def poll(
    payload: _Poll, request: Request, db: Session = Depends(get_db), p: RemoteProbe = Depends(current_probe)
) -> dict:
    _seen(p, payload, client_ip(request))
    db.commit()
    probe_hub.hub.settings_rev[p.id] = payload.settings_rev
    answer: dict = {"job": probe_hub.hub.next_for(p.id, payload.active)}
    if payload.settings_rev is not None:
        wanted = probe_hub.settings_for(db, p)
        if wanted["rev"] != payload.settings_rev:
            answer["settings"] = wanted
    probe_hub.hub.targets_rev[p.id] = payload.targets_rev
    if payload.targets_rev is not None:
        targets = device_sync.targets_for(db, p.id)
        answer["targets_rev"] = targets["rev"]
        if targets["rev"] != payload.targets_rev:
            answer["targets"] = targets
    return answer


class _Rows(BaseModel):
    kind: Literal["ping", "wan", "voip", "traceroute", "health", "speedtest", "retransmission"]
    id: int | None = None
    rows: list[dict] = Field(max_length=device_sync.MAX_ROWS)


class _Results(BaseModel):
    items: list[_Rows] = Field(max_length=device_sync.MAX_TARGETS + 10)


@agent_router.post("/cursors", include_in_schema=False)
def result_cursors(db: Session = Depends(get_db), p: RemoteProbe = Depends(current_probe)) -> dict:
    """Bis wohin die Messwerte dieser Probe schon vorliegen."""
    return {"cursors": device_sync.cursors(db, p.id)}


@agent_router.post("/results", include_in_schema=False)
def store_results(
    payload: _Results, db: Session = Depends(get_db), p: RemoteProbe = Depends(current_probe)
) -> dict:
    pings = []
    for item in payload.items:
        added = device_sync.ingest(db, p.id, item.kind, item.id, item.rows)
        if added and item.kind == "ping" and item.id is not None:
            pings.append((item.id, item.rows))
    db.commit()
    for job_id, rows in pings:
        device_sync.publish_pings(job_id, rows)
    return {}


@agent_router.post("/jobs/{job_id}", include_in_schema=False)
def job_result(job_id: str, payload: _Result, p: RemoteProbe = Depends(current_probe)) -> dict:
    if not probe_hub.hub.deliver(p.id, job_id, payload.result, payload.error):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Auftrag nicht mehr vorhanden")
    return {}

"""Probes: Verwaltung beim Master, Kopplung dieses Geräts und die Schnittstelle für die Probes selbst."""

from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import client_ip, get_current_user, require_admin
from app.core.security import RateLimiter
from app.core.timeutils import utcnow
from app.db.session import get_db
from app.models.remote_probe import RemoteProbe
from app.models.user import User
from app.schemas.schemas import (
    ProbeJoinRequest,
    RemoteProbeCodeOut,
    RemoteProbeCodeRequest,
    RemoteProbeCreate,
    RemoteProbeIn,
    RemoteProbeOut,
)
from app.services import audit, probe_agent, probe_hub, probe_link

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
    p = RemoteProbe(name=payload.name, location=payload.location.strip(), kind=payload.kind)
    code = _code(p, payload.address)
    db.add(p)
    _flush(db)
    audit.record(
        db, "probe_create", user_id=user.id, username=user.username, detail=p.name, ip=client_ip(request)
    )
    db.commit()
    return RemoteProbeCodeOut(probe=_out(db, p), code=code)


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
    db.delete(p)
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
    return answer


@agent_router.post("/jobs/{job_id}", include_in_schema=False)
def job_result(job_id: str, payload: _Result, p: RemoteProbe = Depends(current_probe)) -> dict:
    if not probe_hub.hub.deliver(p.id, job_id, payload.result, payload.error):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Auftrag nicht mehr vorhanden")
    return {}

"""Laufzeit-Einstellungen (nur admin). Persistiert im KV-Store und wirkt auf
den Scheduler."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import client_ip, require_admin
from app.core.config import settings
from app.db.session import get_db
from app.models.remote_probe import RemoteProbe
from app.models.user import User
from app.schemas.schemas import SettingsOut, SettingsUpdate
from app.services import audit, kvstore, runtime_settings
from app.workers.scheduler import scheduler_service

router = APIRouter(prefix="/api/settings", tags=["settings"])


def ensure_unmanaged(db: Session) -> None:
    """Auf einer Probe gibt der Master die Einstellungen vor; lokale Änderungen wären wirkungslos."""
    master = runtime_settings.managed_by(db)
    if master:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Diese Einstellungen gibt der Master {master} vor – bitte dort ändern."
        )


def _current(db: Session) -> SettingsOut:
    return SettingsOut(
        **runtime_settings.values(db),
        ping_raw_retention_days=settings.ping_raw_retention_days,
        timezone=settings.timezone,
        managed_by=runtime_settings.managed_by(db),
        probes=db.scalar(select(func.count(RemoteProbe.id)).where(RemoteProbe.status == "active")) or 0,
    )


@router.get("", response_model=SettingsOut)
def get_current_settings(db: Session = Depends(get_db), _: User = Depends(require_admin)) -> SettingsOut:
    return _current(db)


@router.patch("", response_model=SettingsOut)
def update_settings(
    payload: SettingsUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> SettingsOut:
    ensure_unmanaged(db)
    data = payload.model_dump(exclude_unset=True)
    for key, value in data.items():
        kvstore.set_value(db, key, value)
    audit.record(db, "settings_update", user_id=user.id, username=user.username,
                 detail=str(data), ip=client_ip(request))
    db.commit()
    # Probes holen sich den neuen Stand beim nächsten Abruf (alle 3 s)
    scheduler_service.reload_settings()
    return _current(db)

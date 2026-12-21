"""Fehlersuche: Lauf starten, Fortschritt/Ergebnis abrufen, Bericht und Dauerüberwachung daraus erzeugen."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import client_ip, get_current_user, require_admin
from app.api.reports import report_to_out
from app.db.session import get_db, session_scope
from app.models.fault import FaultRun
from app.models.report import Report
from app.models.user import User
from app.schemas.schemas import (
    FaultMonitorOut,
    FaultReportRequest,
    FaultRunOut,
    FaultRunRequest,
    FaultRunSummary,
    ReportOut,
)
from app.services import audit, capture_service, fault_report, fault_service, kvstore
from app.services.ping_manager import ping_manager

router = APIRouter(prefix="/api/faultfinder", tags=["faultfinder"])


def _get(db: Session, run_id: int) -> FaultRun:
    run = db.get(FaultRun, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Lauf nicht gefunden")
    return run


def _finished(db: Session, run_id: int) -> FaultRun:
    run = _get(db, run_id)
    if run.status != "done" or not run.results_json:
        raise HTTPException(status.HTTP_409_CONFLICT, "Der Lauf ist noch nicht abgeschlossen.")
    return run


@router.get("/config")
def get_config(db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> dict:
    """Zuletzt benutzte Eingaben (ohne SNMP-Community) als Vorbelegung."""
    return kvstore.get_value(db, fault_service.CONFIG_KEY, {}) or {}


@router.post("/runs", response_model=FaultRunSummary, status_code=status.HTTP_202_ACCEPTED)
def start_run(
    payload: FaultRunRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> FaultRun:
    """Startet die Messung im Hintergrund; Fortschritt über ``GET /runs/{id}``."""
    try:
        run = fault_service.start(db, payload.model_dump())
    except fault_service.FaultBusy as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (ValueError, capture_service.CaptureValidationError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    audit.record(
        db,
        "fault_run",
        user_id=user.id,
        username=user.username,
        detail=f"run={run.id}",
        ip=client_ip(request),
    )
    db.commit()
    return run


@router.get("/runs", response_model=list[FaultRunSummary])
def list_runs(
    limit: int = 50, db: Session = Depends(get_db), _: User = Depends(get_current_user)
) -> list[FaultRun]:
    q = select(FaultRun).order_by(FaultRun.ts.desc()).limit(max(1, min(limit, 500)))
    return list(db.execute(q).scalars().all())


@router.get("/runs/{run_id}", response_model=FaultRunOut)
def get_run(run_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)) -> FaultRunOut:
    run = _get(db, run_id)
    out = FaultRunOut.model_validate(run)
    if run.results_json:
        results = json.loads(run.results_json)
        # Einzelwerte braucht nur der Bericht.
        for t in results["data"]["targets"]:
            for key in ("idle", "load"):
                if t.get(key):
                    t[key].pop("series", None)
        out.results = results
    return out


@router.delete("/runs/{run_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_run(run_id: int, db: Session = Depends(get_db), user: User = Depends(require_admin)) -> None:
    run = _get(db, run_id)
    if run.status == "running":
        raise HTTPException(status.HTTP_409_CONFLICT, "Der Lauf ist noch nicht abgeschlossen.")
    db.delete(run)
    audit.record(db, "fault_run_delete", user_id=user.id, username=user.username, detail=str(run_id))
    db.commit()


@router.post("/runs/{run_id}/report", response_model=ReportOut, status_code=status.HTTP_201_CREATED)
async def create_report(
    run_id: int,
    payload: FaultReportRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
) -> ReportOut:
    _finished(db, run_id)
    ip = client_ip(request)

    def _job() -> int:
        with session_scope() as s:
            report = fault_report.generate(s, _finished(s, run_id), payload.model_dump())
            audit.record(
                s,
                "report_create",
                user_id=user.id,
                username=user.username,
                detail=f"report={report.id} {report.report_no} fault_run={run_id}",
                ip=ip,
            )
            return report.id

    report = db.get(Report, await asyncio.to_thread(_job))
    if report is None:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Report nicht gefunden")
    return report_to_out(report)


@router.post("/runs/{run_id}/monitor", response_model=FaultMonitorOut)
def monitor(
    run_id: int, db: Session = Depends(get_db), user: User = Depends(require_admin)
) -> FaultMonitorOut:
    """Dauerping zu allen erreichbaren Zielen des Laufs – Datenbasis für sporadische Fehler."""
    run = _finished(db, run_id)
    jobs, running = fault_service.start_monitoring(db, json.loads(run.results_json or "{}")["data"])
    for job in jobs:
        ping_manager.start(job)
    audit.record(
        db, "fault_monitor", user_id=user.id, username=user.username, detail=f"run={run_id} neu={len(jobs)}"
    )
    db.commit()
    return FaultMonitorOut(started=len(jobs), already_running=running)

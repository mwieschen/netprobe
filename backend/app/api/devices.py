"""Gemeinsames für Ziele, die auf verschiedenen Geräten gemessen werden (siehe ``device_sync``)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import session_scope
from app.models.remote_probe import RemoteProbe
from app.services import probe_hub


def device_ids(db: Session, chosen: list[int]) -> list[int | None]:
    """Auswahl der Oberfläche (0 = dieses Gerät) → Werte für ``device_id``."""
    known = set(db.execute(select(RemoteProbe.id)).scalars()) | {0}
    if set(chosen) - known:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Ausgewählte Probe nicht gefunden")
    return [d or None for d in dict.fromkeys(chosen)]


def ensure_own(row: Any) -> None:
    """Ziele, die der Master vorgibt, sind auf der Probe nicht änderbar."""
    if row.master_id is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Dieses Ziel gibt der Master vor – bitte dort ändern."
        )


async def run_remote(device_id: int, kind: str, target_id: int | None = None) -> None:
    """Auf einer Probe messen lassen; danach liegt das Ergebnis in der Datenbank."""

    def job() -> None:
        with session_scope() as db:
            probe_hub.run_on_probe(db, device_id, kind, target_id)

    try:
        await asyncio.to_thread(job)
    except probe_hub.ProbeError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

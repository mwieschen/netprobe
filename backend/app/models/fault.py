"""ORM-Modell der Fehlersuche (Eingrenzung der Störungsursache über alle Abschnitte)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutils import utcnow
from app.db.base import Base, utc_column


class FaultRun(Base):
    """Ein Lauf der Fehlersuche. Messdaten und Auswertung liegen als JSON-Snapshot vor
    (wie ``DiagnosticRun``); der Bericht wird daraus erzeugt."""

    __tablename__ = "fault_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = utc_column(default=utcnow, index=True, nullable=False)
    finished_at: Mapped[datetime | None] = utc_column(nullable=True)
    # "running" | "done" | "error"
    status: Mapped[str] = mapped_column(String(16), default="running", nullable=False)
    # Fortschritt für die Oberfläche
    phase: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    progress: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Ergebnis: "ok" | "warn" | "fail" und Kernaussage
    level: Mapped[str | None] = mapped_column(String(8), nullable=True)
    headline: Mapped[str | None] = mapped_column(String(400), nullable=True)
    # Eingaben (ohne SNMP-Community) und {"data": Messwerte, "verdict": Auswertung}
    config_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    results_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

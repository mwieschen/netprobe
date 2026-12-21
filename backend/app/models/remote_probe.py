"""ORM-Modell der Probes: weitere netprobe-Geräte, die auf Kommando des Masters mitmessen."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.timeutils import utcnow
from app.db.base import Base, utc_column


class RemoteProbe(Base):
    """Eine beim Master angelegte Probe. Tokens liegen nur als SHA-256 vor."""

    __tablename__ = "remote_probes"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    # Freitext, z. B. „1. OG, Verteiler West“
    location: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    # "lan" (gleicher Standort) | "remote" (anderer Standort, z. B. hinter dem VPN)
    kind: Mapped[str] = mapped_column(String(8), default="lan", nullable=False)
    # Geplante Messungen ohne Ziel; Intervall und Server wie beim Master
    speedtest_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    retrans_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # "pending" (Kopplungscode erzeugt) | "active"
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    # Einmaliger Kopplungscode bis zur Anmeldung, danach der dauerhafte Zugang
    enroll_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    enroll_expires: Mapped[datetime | None] = utc_column(nullable=True)
    token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = utc_column(default=utcnow, nullable=False)
    last_seen: Mapped[datetime | None] = utc_column(nullable=True)
    last_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hostname: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    version: Mapped[str] = mapped_column(String(32), default="", nullable=False)
    addresses_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)

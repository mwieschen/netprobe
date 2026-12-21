"""Laufzeit-Einstellungen: eine Stelle, die festlegt, welcher Wert gerade gilt.

Reihenfolge: Vorgabe des Masters (nur auf einer gekoppelten Probe) → auf diesem Gerät gespeichert
(KV-Store) → Startwert aus Env-Datei/Standard. Die Vorgabe des Masters liegt als eigener Eintrag
darüber; die eigenen Werte bleiben unverändert und gelten nach dem Trennen wieder.

Verteilt wird nur, was in ``ManagedSettings`` steht. Bewusst nicht dabei: Geheimnisse, Pfade,
Interfaces, Adressen und Aufbewahrungsfristen (eine Verkürzung würde auf der Probe Daten löschen).
"""

from __future__ import annotations

import hashlib
import json
import threading
from typing import Annotated, Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from app import __version__
from app.core.config import settings
from app.services import kvstore

KV_LINK = "probe_link"
KV_MANAGED = "managed_settings"
KV_TARGETS = "managed_targets"

_Int = Annotated[int, Field(ge=0, le=10**9)]
_Num = Annotated[float, Field(ge=0, le=1e9, allow_inf_nan=False)]


class ManagedSettings(BaseModel):
    """Vom Master verteilte Werte. Alle optional: Master und Probe können verschiedene Versionen haben."""

    # Automatisierung und geplante Tests (Seiten „Scheduler“ und „Einstellungen“)
    scheduler_enabled: bool = True
    speedtest_enabled: bool = True
    speedtest_interval_min: _Int = 0
    speedtest_server_id: _Int | None = None
    retrans_enabled: bool = True
    retrans_scheduled_interval_min: _Int = 0
    # Grenzen für Mitschnitte
    capture_max_duration_s: _Int = 0
    capture_max_size_mb: _Int = 0
    # Schwellwerte, damit beide Geräte gleich bewerten
    retrans_warn_threshold_pct: _Num = 0
    retrans_alert_threshold_pct: _Num = 0
    analysis_broadcast_warn_pct: _Num = 0
    analysis_multicast_warn_pct: _Num = 0
    analysis_tcp_retransmission_warn_pct: _Num = 0
    analysis_tcp_reset_warn: _Int = 0
    report_ping_loss_warn_pct: _Num = 0
    report_udp_loss_warn_pct: _Num = 0
    report_tcp_retransmit_warn: _Int = 0
    report_jitter_warn_ms: _Num = 0
    report_mtu_info_below: _Int = 0
    diagnostics_ping_latency_warn_ms: _Num = 0


KEYS = tuple(ManagedSettings.model_fields)
# Startwerte, bevor KV-Store oder Master sie überschreiben
_BASE = {k: getattr(settings, k) for k in KEYS}
_MISSING = object()
# Schützt Änderungen an der Kopplung gegen gleichzeitig eintreffende Vorgaben
link_lock = threading.Lock()


def _managed(db: Session) -> dict | None:
    # Ohne Kopplung gilt nie eine Vorgabe, auch wenn ein Rest davon gespeichert ist.
    return kvstore.get_value(db, KV_MANAGED, None) if kvstore.get_value(db, KV_LINK, None) else None


def managed_by(db: Session) -> str | None:
    """Adresse des Masters, wenn er die Einstellungen dieses Geräts vorgibt."""
    return kvstore.get_value(db, KV_LINK, {})["address"] if _managed(db) else None


def _own(db: Session, key: str) -> Any:
    """Gespeicherter Wert; ein unbrauchbarer darf den Start des Dienstes nicht verhindern."""
    value = kvstore.get_value(db, key, _BASE[key])
    try:
        return getattr(ManagedSettings.model_validate({key: value}), key)
    except ValidationError:
        return _BASE[key]


def values(db: Session) -> dict[str, Any]:
    """Die geltenden Werte aller verteilbaren Einstellungen."""
    forced = (_managed(db) or {}).get("values", {})
    out = {}
    for key in KEYS:
        value = forced.get(key, _MISSING)
        out[key] = _own(db, key) if value is _MISSING else value
    return out


def refresh(db: Session) -> None:
    """Überträgt die geltenden Werte auf das ``settings``-Objekt."""
    for key, value in values(db).items():
        setattr(settings, key, value)


def revision(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def applied_revision(db: Session) -> str:
    """Zuletzt übernommener Stand; leer nach einem Update, weil es neue Einstellungen kennen kann."""
    managed = _managed(db)
    return managed["rev"] if managed and managed.get("version") == __version__ else ""


def store_managed(db: Session, link: dict, rev: str, data: dict) -> bool:
    """Speichert die Vorgabe des Masters; ``False``, wenn die Kopplung inzwischen gelöst oder ersetzt ist.

    Wirft ``ValidationError`` bei unbrauchbaren Werten; dann bleibt der bisherige Stand gültig.
    """
    clean = ManagedSettings.model_validate(data).model_dump(exclude_unset=True)
    with link_lock:
        current = kvstore.get_value(db, KV_LINK, None)
        if not current or current["since"] != link["since"]:
            return False
        kvstore.set_value(db, KV_MANAGED, {"rev": rev, "version": __version__, "values": clean})
        db.commit()
    return True


def set_link(db: Session, link: dict | None) -> None:
    """Kopplung setzen oder lösen; die Vorgabe eines bisherigen Masters entfällt dabei."""
    with link_lock:
        kvstore.set_value(db, KV_LINK, link)
        kvstore.set_value(db, KV_MANAGED, None)
        kvstore.set_value(db, KV_TARGETS, None)
        db.commit()

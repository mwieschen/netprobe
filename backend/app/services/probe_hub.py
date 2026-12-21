"""Master-Seite der Probes: Anlegen, Anmelden, Aufträge verteilen und Ergebnisse einsammeln.

Aufträge leben nur im Speicher: Sie gehören immer zu einer laufenden Fehlersuche, und die
übersteht einen Neustart ebenfalls nicht. Probes holen ihre Aufträge selbst ab (Polling), der
Master muss sie also nicht erreichen können.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutils import utcnow
from app.models.remote_probe import RemoteProbe
from app.services import device_sync, runtime_settings, wachtl_service
from app.services.probe_link import JOBS, make_code, split_address, validation_text

ONLINE_S = 20
ENROLL_TTL = timedelta(hours=48)
MAX_PROBES = 16
# Unter dem Zeitlimit von nginx (320 s)
_RUN_TIMEOUT_S = 280


class ProbeError(RuntimeError):
    pass


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def is_online(p: RemoteProbe) -> bool:
    return (
        p.status == "active"
        and p.last_seen is not None
        and utcnow() - p.last_seen < timedelta(seconds=ONLINE_S)
    )


def reachable_address(p: RemoteProbe) -> str | None:
    """Adresse, unter der der Master die Probe direkt erreicht.

    Steht die Absenderadresse nicht an einer Schnittstelle der Probe, liegt NAT dazwischen –
    ein Ping träfe dann den Router dort und nicht die Probe.
    """
    return p.last_ip if p.last_ip and p.last_ip in json.loads(p.addresses_json) else None


# --------------------------------------------------------------------------- #
# Anlegen und Anmelden
# --------------------------------------------------------------------------- #


def new_code(p: RemoteProbe, address: str) -> str:
    """Neuer Kopplungscode; ein bisheriger Zugang der Probe bleibt bis zur Neuanmeldung gültig."""
    split_address(address)
    pin, error = wachtl_service.tls_pin()
    if not pin:
        raise ProbeError(f"Kein HTTPS-Zertifikat eingerichtet, install.sh erneut ausführen. {error or ''}")
    token = secrets.token_urlsafe(24)
    p.enroll_hash, p.enroll_expires = _hash(token), utcnow() + ENROLL_TTL
    return make_code(address.strip(), pin, token)


def enroll(db: Session, token: str) -> tuple[RemoteProbe, str] | None:
    """Kopplungscode einlösen (genau einmal) → (Probe, dauerhaftes Token)."""
    p = db.execute(select(RemoteProbe).where(RemoteProbe.enroll_hash == _hash(token))).scalar_one_or_none()
    if p is None or p.enroll_expires is None or p.enroll_expires < utcnow():
        return None
    full = f"{p.id}.{secrets.token_urlsafe(32)}"
    p.token_hash, p.status = _hash(full), "active"
    p.enroll_hash = p.enroll_expires = None
    return p, full


def authenticate(db: Session, token: str) -> RemoteProbe | None:
    pid = token.partition(".")[0]
    if not (pid.isascii() and pid.isdigit()) or len(pid) > 9:
        return None
    p = db.get(RemoteProbe, int(pid))
    if p is None or p.status != "active" or not hmac.compare_digest(p.token_hash or "", _hash(token)):
        return None
    return p


# --------------------------------------------------------------------------- #
# Einstellungen verteilen
# --------------------------------------------------------------------------- #


def settings_for(db: Session, p: RemoteProbe) -> dict:
    """Stand der Einstellungen für diese Probe → ``{"rev", "values"}``."""
    values = runtime_settings.values(db)
    # Ob diese beiden laufen, ist je Gerät wählbar; Intervall und Server sind überall gleich.
    values["speedtest_enabled"], values["retrans_enabled"] = p.speedtest_enabled, p.retrans_enabled
    return {"rev": runtime_settings.revision(values), "values": values}


def settings_state(db: Session, p: RemoteProbe) -> str | None:
    if not is_online(p) or p.id not in hub.settings_rev:
        return None
    rev, targets = hub.settings_rev[p.id], hub.targets_rev.get(p.id)
    if rev is None or targets is None:
        return "unsupported"
    done = rev == settings_for(db, p)["rev"] and targets == device_sync.targets_for(db, p.id)["rev"]
    return "current" if done else "pending"


def run_on_probe(db: Session, device_id: int, kind: str, target_id: int | None = None) -> None:
    """Misst sofort auf einer Probe und wartet, bis das Ergebnis hier gespeichert ist."""
    p = db.get(RemoteProbe, device_id)
    if p is None:
        raise ProbeError("Probe nicht gefunden.")
    if not is_online(p):
        raise ProbeError(f"Probe „{p.name}“ ist nicht verbunden.")
    if hub.targets_rev.get(p.id) is None:
        raise ProbeError(f"Probe „{p.name}“ braucht ein Update.")
    name = p.name
    # Während der Messung keine Transaktion offen halten
    db.rollback()
    try:
        hub.wait(hub.submit(device_id, "run", {"kind": kind, "id": target_id}), _RUN_TIMEOUT_S)
    except ProbeError as exc:
        raise ProbeError(f"Probe „{name}“: {exc}") from exc


# --------------------------------------------------------------------------- #
# Aufträge
# --------------------------------------------------------------------------- #


@dataclass
class Job:
    id: str
    probe_id: int
    kind: str
    params: dict
    start_at: float
    done: threading.Event = field(default_factory=threading.Event)
    result: BaseModel | None = None
    error: str | None = None


class Hub:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        # Zuletzt gemeldeter Stand der Einstellungen je Probe (None: Probe kennt die Verteilung nicht)
        self.settings_rev: dict[int, str | None] = {}
        # Dasselbe für die Ziele (None: Probe vor 1.8.0)
        self.targets_rev: dict[int, str | None] = {}

    def submit(self, probe_id: int, kind: str, params: dict, start_at: float = 0.0) -> Job:
        job = Job(secrets.token_hex(12), probe_id, kind, JOBS[kind][0](**params).model_dump(), start_at)
        with self._lock:
            self._jobs[job.id] = job
        return job

    def next_for(self, probe_id: int, active: list[str]) -> dict | None:
        """Nächster Auftrag, den die Probe nicht schon bearbeitet. Ging eine Antwort verloren,
        wird derselbe Auftrag dadurch beim nächsten Abruf erneut ausgeliefert."""
        with self._lock:
            waiting = [j for j in self._jobs.values() if j.probe_id == probe_id and not j.done.is_set()]
        job = next((j for j in waiting if j.id not in active), None)
        if job is None:
            return None
        # Relativ statt absolut: die Uhren der Geräte müssen nicht übereinstimmen.
        delay = max(0.0, job.start_at - time.time())
        return {"id": job.id, "kind": job.kind, "params": job.params, "start_in_s": round(delay, 3)}

    def deliver(self, probe_id: int, job_id: str, result: dict | None, error: str | None) -> bool:
        """Nimmt ein Ergebnis an; ``False``, wenn der Auftrag nicht (mehr) existiert."""
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None or job.probe_id != probe_id or job.done.is_set():
            return False
        if error or result is None:
            job.error = (error or "ohne Ergebnis")[:300]
        else:
            try:
                job.result = JOBS[job.kind][1].model_validate(result)
            except ValidationError as exc:
                job.error = f"unbrauchbares Ergebnis ({validation_text(exc)})"
        job.done.set()
        return True

    def wait(self, job: Job, timeout: float) -> Any:
        """Wartet auf das Ergebnis (Modell aus ``JOBS``); der Auftrag ist danach in jedem Fall erledigt."""
        try:
            if not job.done.wait(max(0.0, timeout)):
                raise ProbeError("keine Rückmeldung")
            if job.error or job.result is None:
                raise ProbeError(job.error or "ohne Ergebnis")
            return job.result
        finally:
            self.cancel(job)

    def cancel(self, job: Job) -> None:
        with self._lock:
            self._jobs.pop(job.id, None)


hub = Hub()

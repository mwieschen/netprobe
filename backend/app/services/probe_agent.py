"""Probe-Seite: verbindet dieses Gerät mit einem Master und führt dessen Messaufträge aus.

Die Verbindung geht immer von hier aus (HTTPS, siehe ``probe_link``). Ausgeführt werden nur die
Auftragsarten aus ``probe_link.JOBS``; alle Eingaben werden vor der Ausführung geprüft.
"""

from __future__ import annotations

import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app import __version__
from app.core.logging import get_logger
from app.core.timeutils import utcnow
from app.db.session import session_scope
from app.services import (
    capture_service,
    device_sync,
    fault_service,
    iperf_service,
    kvstore,
    probe_link,
    runtime_settings,
    speedtest_service,
    traceroute_service,
    voip_service,
    wan_service,
)
from app.services import health as health_framework
from app.services.parsers import parse_iperf3_json
from app.services.probe_link import LinkError
from app.services.proc import run_sync
from app.services.runtime_settings import KV_LINK
from app.services.wachtl_notify import decrypt_secret, encrypt_secret
from app.workers.scheduler import scheduler_service

log = get_logger("netprobe.probe")

POLL_S = 3.0
_IDLE_S = 5.0
_MAX_BACKOFF_S = 30.0
# So lange versucht die Probe ein Ergebnis abzuliefern (z. B. weil die Leitung gerade weg ist).
_UPLOAD_S = 90.0
# Messwerte der Dauerüberwachung sammeln und in diesem Abstand abliefern
_PUSH_S = 10.0
# Beim Nachliefern nach einem Ausfall zwischendurch wieder beim Master melden
_PUSH_BUDGET_S = 8.0


def _addresses() -> list[str]:
    return [
        a["local"]
        for link in fault_service._ip_json("-4", "addr", "show")
        for a in link.get("addr_info", [])
        if a.get("local") and a.get("scope") == "global"
    ][:20]


def _identity() -> dict:
    return {"hostname": socket.gethostname()[:100], "version": __version__, "addresses": _addresses()}


# --------------------------------------------------------------------------- #
# Kopplung
# --------------------------------------------------------------------------- #


def join(db: Session, code: str) -> dict:
    """Kopplungscode einlösen und Zugang (verschlüsselt) speichern."""
    data = probe_link.parse_code(code)
    answer = probe_link.request(
        data["address"], data["pin"], "/enroll", {"token": data["token"], **_identity()}
    )
    token, name = answer.get("token"), answer.get("name")
    if not isinstance(token, str) or not isinstance(name, str):
        raise LinkError("Unerwartete Antwort des Masters.")
    link = {
        "address": data["address"],
        "pin": data["pin"],
        "token": encrypt_secret(token),
        "name": name[:100],
        "since": utcnow().isoformat(),
    }
    previous = kvstore.get_value(db, KV_LINK, None)
    # Neu gekoppelt mit demselben Master: seine Ziele samt Verlauf weiterverwenden
    released = {} if previous and previous["pin"] == link["pin"] else device_sync.release_targets(db)
    runtime_settings.set_link(db, link)
    scheduler_service.reload_settings()
    device_sync.activate(released)
    agent.wake()
    return status(db)


def leave(db: Session) -> None:
    """Verbindung trennen; danach gelten wieder die eigenen Einstellungen dieses Geräts."""
    runtime_settings.set_link(db, None)
    scheduler_service.reload_settings()
    device_sync.activate(device_sync.release_targets(db))
    agent.wake()


def status(db: Session) -> dict:
    """Zustand für die Oberfläche; enthält nie das Token."""
    link = kvstore.get_value(db, KV_LINK, None)
    if not link:
        return {"linked": False}
    return {
        "linked": True,
        "master": link["address"],
        "name": link["name"],
        "since": link["since"],
        "connected": agent.connected,
        "busy": agent.busy,
        "error": agent.error,
        "managed": runtime_settings.managed_by(db) is not None,
    }


# --------------------------------------------------------------------------- #
# Messungen
# --------------------------------------------------------------------------- #


def measure(job: probe_link.MeasureJob, master: str) -> dict:
    """Misst wie der Master in der Phase „Alle Abschnitte gleichzeitig“, nur von hier aus."""
    warnings: list[str] = []
    iface = capture_service.resolve_default_interface()
    own = fault_service.environment(iface)
    link0 = fault_service.link_counters(iface)
    targets: list[tuple[str, str, int | None]] = [("master", master, None)]
    if own.get("gateway"):
        targets.insert(0, ("gateway", own["gateway"], None))
    targets += [(t.key, t.host, t.port) for t in job.targets]

    # Ein geplanter Speedtest auf der Probe würde die Werte verfälschen.
    with session_scope() as db:
        have_lock = kvstore.acquire_lock(db, speedtest_service.SPEEDTEST_LOCK, ttl_s=job.seconds + 120)
    if not have_lock:
        warnings.append("Auf der Probe lief gleichzeitig ein Speedtest.")
    try:
        with ThreadPoolExecutor(max_workers=2 * len(targets) + 6) as pool:
            pings = [pool.submit(fault_service.ping_series, host, job.seconds) for _, host, _ in targets]
            tcps = [
                pool.submit(fault_service.tcp_probe, host, port, 5, job.seconds / 5) if port else None
                for _, host, port in targets
            ]
            servers = dict.fromkeys([*fault_service.dns_servers(), *fault_service.PUBLIC_DNS])
            dns_f = [pool.submit(fault_service.dns_probe, s) for s in servers]
            l2_f = pool.submit(fault_service.layer2_probe, iface, min(max(job.seconds, 35), 120))
            out = []
            for (key, host, _port), ping_f, tcp_f in zip(targets, pings, tcps, strict=True):
                series, _period, err = ping_f.result()
                tcp = tcp_f.result() if tcp_f else None
                out.append({"key": key, "host": host, "series": series, "error": err, "tcp": tcp})
            dns = [f.result() for f in dns_f]
            l2 = l2_f.result()
    finally:
        if have_lock:
            with session_scope() as db:
                kvstore.release_lock(db, speedtest_service.SPEEDTEST_LOCK)
    fault_service.apply_link_delta(own, link0, fault_service.link_counters(iface))
    return {"own": own, "targets": out, "dns": dns, "l2": l2, "warnings": warnings}


def throughput(job: probe_link.ThroughputJob, master: str) -> dict:
    """iperf3 zum Master, beide Richtungen nacheinander."""
    out: dict = {"to_master": None, "from_master": None, "retransmits": None, "error": None}
    for key, reverse in (("to_master", False), ("from_master", True)):
        args = iperf_service.build_client_args(master, job.port, job.seconds, job.parallel, False, reverse)
        proc = run_sync(args, timeout=job.seconds + 15)
        res = parse_iperf3_json(proc.stdout)
        if not res.ok:
            out["error"] = (res.error if proc.stdout.strip() else proc.stderr.strip()) or "iperf3-Fehler"
            break
        out[key] = res.recv_mbps if res.recv_mbps is not None else res.sent_mbps
        if res.retransmits is not None:
            out["retransmits"] = (out["retransmits"] or 0) + res.retransmits
    return out


def _shorten(value: Any) -> Any:
    """Fehlertexte externer Programme können beliebig lang sein; der Master nimmt 200 Zeichen an."""
    if isinstance(value, str):
        return value[:200]
    if isinstance(value, dict):
        return {k: v if k == "series" else _shorten(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_shorten(v) for v in value]
    return value


def run_now(job: probe_link.RunJob) -> dict:
    """Einzelne Messung mit dem normalen Dienst; das Ergebnis geht danach mit den übrigen Werten raus."""
    with session_scope() as db:
        if job.kind == "speedtest":
            if not kvstore.acquire_lock(db, speedtest_service.SPEEDTEST_LOCK, ttl_s=600):
                raise RuntimeError("Es läuft bereits ein Speedtest.")
            try:
                speedtest_service.run_speedtest(db, source="manual")
                db.commit()
            finally:
                kvstore.release_lock(db, speedtest_service.SPEEDTEST_LOCK)
            return {}
        model = device_sync.KINDS[job.kind].target
        target = db.query(model).filter(model.master_id == job.id).first()
        if target is None:
            raise RuntimeError("Das Ziel ist dort noch nicht angekommen.")
        if job.kind == "wan":
            wan_service.run_target(db, target)
        elif job.kind == "voip":
            voip_service.run_test(db, target, source="manual")
        elif job.kind == "health":
            health_framework.run_probe(db, target, source="manual")
        else:
            traceroute_service.run(
                db,
                host=target.host,
                mode=target.mode,
                tcp_port=target.tcp_port,
                queries=target.queries,
                max_hops=target.max_hops,
                resolve_geo=target.resolve_geo,
                source="manual",
                target_id=target.id,
            )
    return {}


def execute(kind: str, params: dict, master: str) -> dict:
    job = probe_link.JOBS[kind][0].model_validate(params)
    if isinstance(job, probe_link.MeasureJob):
        raw = measure(job, master)
    elif isinstance(job, probe_link.ThroughputJob):
        raw = throughput(job, master)
    elif isinstance(job, probe_link.RunJob):
        raw = run_now(job)
    else:
        raw = fault_service._speedtest()
    return probe_link.JOBS[kind][1].model_validate(_shorten(raw)).model_dump()


# --------------------------------------------------------------------------- #
# Hintergrund-Thread
# --------------------------------------------------------------------------- #


class Agent:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._active: set[str] = set()
        self._lock = threading.Lock()
        self.connected = False
        self.error: str | None = None
        # Zuletzt gelieferter Zeitstempel je Ziel; None = beim Master erfragen
        self._cursors: dict[str, str] | None = None
        self._cursor_link = ""
        self._push_lock = threading.Lock()
        self._next_push = 0.0

    @property
    def busy(self) -> bool:
        return bool(self._active)

    def start(self) -> None:
        if self._thread and self._thread.is_alive() and not self._stop.is_set():
            return
        # Eigene Ereignisse je Thread: ein noch auslaufender alter Thread wird nicht wiederbelebt.
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._loop, name="probe-agent", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def _link(self) -> dict | None:
        with session_scope() as db:
            link = kvstore.get_value(db, KV_LINK, None)
            rev = runtime_settings.applied_revision(db)
            targets_rev = device_sync.applied_revision(db)
        if not link:
            self.error = None
            return None
        token = decrypt_secret(link["token"])
        if token is None:
            self.error = "Zugang nicht lesbar (Geheimschlüssel geändert) – bitte neu koppeln."
            return None
        return {**link, "token": token, "settings_rev": rev, "targets_rev": targets_rev}

    def _loop(self) -> None:
        stop, wake = self._stop, self._wake
        pause = POLL_S
        while not stop.is_set():
            try:
                pause = self.step(pause)
            except Exception as exc:  # noqa: BLE001 - der Agent muss weiterlaufen
                log.exception("Probe-Agent")
                self.connected, self.error, pause = False, str(exc)[:200], _MAX_BACKOFF_S
            wake.wait(pause)
            wake.clear()

    def step(self, pause: float = POLL_S) -> float:
        """Ein Abruf beim Master → Wartezeit bis zum nächsten."""
        link = self._link()
        if link is None:
            self.connected = False
            # Kopplung per install.sh landet nur in der Datenbank: regelmäßig nachsehen.
            return _IDLE_S
        with self._lock:
            active = sorted(self._active)
        body = {
            "active": active,
            "settings_rev": link["settings_rev"],
            "targets_rev": link["targets_rev"],
            **_identity(),
        }
        try:
            answer = probe_link.request(link["address"], link["pin"], "/poll", body, link["token"])
        except LinkError as exc:
            if self.error is None:
                log.warning("Verbindung zum Master: %s", exc)
            gone = "Der Master kennt diese Probe nicht mehr – bitte neu koppeln."
            self.connected, self.error = False, gone if exc.status == 401 else str(exc)
            return min(max(pause, POLL_S) * 1.5, _MAX_BACKOFF_S)
        if not self.connected:
            log.info("Mit dem Master %s verbunden", link["address"])
        self.connected = True
        wanted = answer.get("settings")
        error = self._apply_settings(link, wanted) if isinstance(wanted, dict) else None
        targets = answer.get("targets")
        if isinstance(targets, dict):
            error = self._apply_targets(link, targets) or error
        self.error = error
        job = answer.get("job")
        if isinstance(job, dict) and job.get("kind") in probe_link.JOBS:
            job_id = str(job.get("id"))
            with self._lock:
                new = job_id not in self._active and len(self._active) < 3
                if new:
                    self._active.add(job_id)
            if new:
                threading.Thread(
                    target=self._work, args=(link, job_id, job), name="probe-job", daemon=True
                ).start()
        # Ein Master vor 1.8.0 nennt keinen Stand und nimmt keine Werte an.
        if "targets_rev" in answer and time.monotonic() >= self._next_push:
            try:
                more = self.push_results(link)
                self._next_push = time.monotonic() + (0 if more else _PUSH_S)
            except LinkError as exc:
                self._next_push = time.monotonic() + 30
                self.error = f"Messwerte noch nicht abgeliefert: {exc}"
        return POLL_S

    def push_results(self, link: dict) -> bool:
        """Liefert neue Messwerte ab → ``True``, wenn noch welche warten."""
        deadline = time.monotonic() + _PUSH_BUDGET_S
        master, pin, token = link["address"], link["pin"], link["token"]
        with self._push_lock:
            if self._cursor_link != link["since"]:
                self._cursors, self._cursor_link = None, link["since"]
            try:
                if self._cursors is None:
                    answer = probe_link.request(master, pin, "/cursors", {}, token)
                    self._cursors = {str(k): str(v) for k, v in (answer.get("cursors") or {}).items()}
                while True:
                    with session_scope() as db:
                        since = datetime.fromisoformat(link["since"])
                        items, after, more = device_sync.outgoing(db, self._cursors, since)
                    if not items:
                        return False
                    probe_link.request(master, pin, "/results", {"items": items}, token, timeout=60)
                    self._cursors.update(after)
                    if not more or time.monotonic() > deadline:
                        return more
            except LinkError:
                # Unklar, ob angekommen: beim nächsten Mal den Stand des Masters erfragen
                self._cursors = None
                raise

    def _apply_targets(self, link: dict, wanted: dict) -> str | None:
        """Ziele des Masters übernehmen → Fehlertext oder ``None``."""
        rev = str(wanted.get("rev"))[:64]
        try:
            with session_scope() as db:
                changed = device_sync.store_targets(db, link, rev, wanted.get("items"))
        except ValidationError as exc:
            error = f"Ziele des Masters nicht übernommen: {probe_link.validation_text(exc)}"
            if error != self.error:
                log.warning(error)
            return error
        device_sync.activate(changed)
        log.info("Ziele des Masters übernommen")
        return None

    def _apply_settings(self, link: dict, wanted: dict) -> str | None:
        """Einstellungen des Masters übernehmen → Fehlertext oder ``None``."""
        try:
            with session_scope() as db:
                stored = runtime_settings.store_managed(
                    db, link, str(wanted.get("rev"))[:64], wanted.get("values") or {}
                )
        except ValidationError as exc:
            error = f"Einstellungen des Masters nicht übernommen: {probe_link.validation_text(exc)}"
            if error != self.error:
                log.warning(error)
            return error
        if stored:
            scheduler_service.reload_settings()
            log.info("Einstellungen des Masters übernommen")
        return None

    def _work(self, link: dict, job_id: str, job: dict) -> None:
        try:
            body: dict = {"result": None, "error": None}
            try:
                self._stop.wait(min(max(float(job.get("start_in_s") or 0), 0), 60))
                master = probe_link.split_address(link["address"])[0]
                body["result"] = execute(job["kind"], job.get("params") or {}, master)
                if job["kind"] == "run":
                    self.push_results(link)
            except ValidationError as exc:
                body["error"] = probe_link.validation_text(exc)
            except Exception as exc:  # noqa: BLE001 - der Master soll den Grund erfahren
                log.warning("Auftrag %s fehlgeschlagen: %s", job["kind"], exc)
                body["error"] = str(exc)[:200] or type(exc).__name__
            self._upload(link, job_id, body)
        finally:
            with self._lock:
                self._active.discard(job_id)

    def _upload(self, link: dict, job_id: str, body: dict) -> None:
        deadline = time.monotonic() + _UPLOAD_S
        path = f"/jobs/{job_id}"
        while not self._stop.is_set():
            try:
                probe_link.request(link["address"], link["pin"], path, body, link["token"], timeout=30)
                return
            except LinkError as exc:
                if exc.status is not None or time.monotonic() > deadline:
                    log.warning("Ergebnis nicht abgeliefert: %s", exc)
                    return
                self._stop.wait(3)


agent = Agent()

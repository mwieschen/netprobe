"""Bericht aus einem Lauf der Fehlersuche (``Report.kind == "fault"``).

Nummer, Snapshot, Prüfsumme, HTML/PDF und Kontrolle laufen über ``customer_report.finalize``
bzw. ``customer_report.verify`` – dieselbe Nachweiskette wie beim Kundenbericht.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.timeutils import utcnow
from app.models.fault import FaultRun
from app.models.report import Report
from app.services import customer_report, fault_report_html


def build_snapshot(db: Session, run: FaultRun, meta: dict) -> dict:
    results = json.loads(run.results_json or "{}")
    data, verdict = results["data"], results["verdict"]
    return {
        "version": 1,
        "kind": "fault",
        "report_no": "ENTWURF",
        "run_id": run.id,
        "generated": utcnow().isoformat(),
        "netprobe_version": data["netprobe_version"],
        "profile": customer_report.get_profile(db),
        "meta": {
            k: str(meta.get(k) or default).strip()
            for k, default in (
                ("title", "Fehlersuche Netzwerk"),
                ("customer", ""),
                ("location", ""),
                ("reference", ""),
                ("tester", ""),
                ("conclusion", ""),
            )
        },
        "data": data,
        "analysis": verdict,
        # gleiche Form wie beim Kundenbericht (Spalte „Ergebnis“ der Berichtsliste)
        "verdict": {"level": verdict["level"], "text": verdict["headline"]},
    }


def generate(db: Session, run: FaultRun, meta: dict) -> Report:
    snap = build_snapshot(db, run, meta)
    data = snap["data"]
    first = (data.get("history") or {}).get("since") or data["started"]
    report = Report(
        title=snap["meta"]["title"],
        kind="fault",
        customer=snap["meta"]["customer"],
        location=snap["meta"]["location"],
        sections="[]",
        data_json="{}",
        period_start=datetime.fromtimestamp(first, UTC),
        period_end=datetime.fromtimestamp(data["finished"], UTC),
        has_pdf=False,
    )
    return customer_report.finalize(db, report, snap, fault_report_html.render)

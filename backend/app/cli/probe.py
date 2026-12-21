"""CLI-Unterbefehl ``probe-join``: dieses Gerät mit einem Master koppeln (auch von ``install.sh --probe``)."""

from __future__ import annotations

import argparse
import os
import sys

from app.db.session import session_scope
from app.services import audit, probe_agent
from app.services.probe_link import LinkError


def probe_join(args: argparse.Namespace) -> None:
    # Bevorzugt per Umgebung: Argumente stehen in der Prozessliste.
    code = args.code or os.environ.get("NETPROBE_PROBE_CODE", "")
    if not code:
        sys.exit("Kopplungscode fehlt (--code oder NETPROBE_PROBE_CODE).")
    try:
        with session_scope() as db:
            out = probe_agent.join(db, code)
            audit.record(db, "probe_join", username="cli", detail=out["master"])
    except (ValueError, LinkError) as exc:
        sys.exit(f"Kopplung fehlgeschlagen: {exc}")
    print(f"Gekoppelt mit {out['master']} als Probe „{out['name']}“.")

"""Ziele und Ergebnisse je Gerät: Probes messen für den Master und liefern an ihn ab

Revision ID: 0021_device_targets
Revises: 0020_remote_probes
Create Date: 2026-12-21
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0021_device_targets"
down_revision: str | None = "0020_remote_probes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TARGETS = ("wan_targets", "voip_servers", "traceroute_targets", "health_probes", "ping_jobs")
_RESULTS = ("traceroutes", "speedtest_results", "retransmission_tests")
_FLAGS = ("speedtest_enabled", "retrans_enabled")


def upgrade() -> None:
    for table in _TARGETS + _RESULTS:
        op.add_column(table, sa.Column("device_id", sa.Integer(), nullable=True))
    for table in _TARGETS:
        op.add_column(table, sa.Column("master_id", sa.Integer(), nullable=True))
    for col in _FLAGS:
        flag = sa.Column(col, sa.Boolean(), nullable=False, server_default=sa.false())
        op.add_column("remote_probes", flag)

    # Bisheriges Verhalten übernehmen: wie der Master, Speedtests nur an anderen Standorten.
    conn = op.get_bind()
    query = "SELECT value FROM app_settings WHERE key = :key"
    for col in _FLAGS:
        if conn.execute(sa.text(query), {"key": col}).scalar() != "false":
            where = " WHERE kind = 'remote'" if col == "speedtest_enabled" else ""
            conn.execute(sa.text(f"UPDATE remote_probes SET {col} = 1{where}"))


def downgrade() -> None:
    for col in _FLAGS:
        op.drop_column("remote_probes", col)
    for table in _TARGETS:
        op.drop_column(table, "master_id")
    for table in _TARGETS + _RESULTS:
        op.drop_column(table, "device_id")

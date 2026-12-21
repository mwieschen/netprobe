"""Fehlersuche: Läufe mit Messdaten und Verdacht

Revision ID: 0019_fault_runs
Revises: 0018_customer_report
Create Date: 2026-12-21
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0019_fault_runs"
down_revision: str | None = "0018_customer_report"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "fault_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ts", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("phase", sa.String(length=200), nullable=False),
        sa.Column("progress", sa.Integer(), nullable=False),
        sa.Column("level", sa.String(length=8), nullable=True),
        sa.Column("headline", sa.String(length=400), nullable=True),
        sa.Column("config_json", sa.Text(), nullable=False),
        sa.Column("results_json", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.create_index("ix_fault_runs_ts", "fault_runs", ["ts"])


def downgrade() -> None:
    op.drop_index("ix_fault_runs_ts", table_name="fault_runs")
    op.drop_table("fault_runs")

"""Kundenbericht: frei zusammengestellte Berichte mit Prüfsumme

Nur neue Spalten an ``reports``; bestehende Reports bekommen ``kind = 'capture'``.

Revision ID: 0018_customer_report
Revises: 0017_wachtl_notify
Create Date: 2026-12-09
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0018_customer_report"
down_revision: str | None = "0017_wachtl_notify"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("reports") as batch:
        batch.add_column(sa.Column("kind", sa.String(length=16), nullable=False, server_default="capture"))
        batch.add_column(sa.Column("report_no", sa.String(length=32), nullable=True))
        batch.add_column(sa.Column("config_json", sa.Text(), nullable=True))
        batch.add_column(sa.Column("period_start", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("period_end", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("sha256", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("html_sha256", sa.String(length=64), nullable=True))
        batch.create_index("ix_reports_report_no", ["report_no"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("reports") as batch:
        batch.drop_index("ix_reports_report_no")
        cols = ("html_sha256", "sha256", "period_end", "period_start", "config_json", "report_no", "kind")
        for col in cols:
            batch.drop_column(col)

"""Add warm_lead and manual_research_notes to leads table (Phase 5 §2.6 Option B)

One migration per logical change (req §5.3).

These two columns support the case-study research workflow — leads sourced from
Toptal / Arc.dev / Gun.io public case studies are marked warm_lead=True and
land in NEEDS_REVIEW for human enrichment before any email is sent.

All columns are nullable-safe / backward-compatible.

Revision ID: 006_warm_lead_fields
Revises: 005_phase4_enums
Create Date: 2026-07-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "006_warm_lead_fields"
down_revision: Union[str, None] = "005_phase4_enums"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "leads",
        sa.Column("warm_lead", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column(
        "leads",
        sa.Column("manual_research_notes", sa.Text(), nullable=True),
    )
    # Index for the human review queue filter: WHERE warm_lead = true AND suppressed = false
    op.create_index(
        "ix_leads_warm_lead",
        "leads",
        ["warm_lead"],
        postgresql_where=sa.text("warm_lead = true"),
    )


def downgrade() -> None:
    op.drop_index("ix_leads_warm_lead", table_name="leads")
    op.drop_column("leads", "manual_research_notes")
    op.drop_column("leads", "warm_lead")

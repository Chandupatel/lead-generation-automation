"""Add directory-sourced enrichment fields to leads (req §2.9)

One migration per logical change (req §5.3): this covers *only* the new
scraper-sourced columns. Lead scoring fields (§3.4) and the tech_stack_profiles
table (§4.5) get their own migrations in Phase 2 and Phase 3.

All columns are nullable — existing rows and the existing three scrapers are
unaffected.

Revision ID: 002_scraper_lead_fields
Revises: 001_initial
Create Date: 2026-07-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "002_scraper_lead_fields"
down_revision: Union[str, None] = "001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("leads", sa.Column("hourly_rate_range", sa.String(50), nullable=True))
    op.add_column("leads", sa.Column("min_project_size", sa.String(50), nullable=True))
    op.add_column(
        "leads",
        sa.Column("tech_specializations", postgresql.ARRAY(sa.Text()), nullable=True),
    )
    op.add_column("leads", sa.Column("team_size_range", sa.String(50), nullable=True))


def downgrade() -> None:
    op.drop_column("leads", "team_size_range")
    op.drop_column("leads", "tech_specializations")
    op.drop_column("leads", "min_project_size")
    op.drop_column("leads", "hourly_rate_range")

"""Add lead quality scoring fields and rating/review_count columns (req §3.4)

One migration per logical change (req §5.3).
Separate from §2.9 scraper fields (migration 002) and the tech_stack_profiles
table (migration 004, Phase 3).

All new columns are nullable — fully backward compatible.

Revision ID: 003_lead_scoring_fields
Revises: 002_scraper_lead_fields
Create Date: 2026-07-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "003_lead_scoring_fields"
down_revision: Union[str, None] = "002_scraper_lead_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Quality scoring fields (req §3.4)
    op.add_column("leads", sa.Column("quality_score", sa.Float(), nullable=True))
    op.add_column(
        "leads",
        sa.Column("quality_score_breakdown", postgresql.JSONB(), nullable=True),
    )
    op.add_column("leads", sa.Column("quality_tier", sa.String(20), nullable=True))
    op.add_column(
        "leads",
        sa.Column("scored_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Index for common filter `?quality_tier=high` (req §3.6)
    op.create_index("ix_leads_quality_tier", "leads", ["quality_tier"])

    # Directory-sourced review/rating fields (populated by GoodFirms etc.)
    op.add_column("leads", sa.Column("rating", sa.Float(), nullable=True))
    op.add_column("leads", sa.Column("review_count", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("leads", "review_count")
    op.drop_column("leads", "rating")
    op.drop_index("ix_leads_quality_tier", table_name="leads")
    op.drop_column("leads", "scored_at")
    op.drop_column("leads", "quality_tier")
    op.drop_column("leads", "quality_score_breakdown")
    op.drop_column("leads", "quality_score")

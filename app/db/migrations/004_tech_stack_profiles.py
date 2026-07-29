"""Add tech_stack_profiles table (req §4.5)

One migration per logical change (req §5.3): this covers the new
tech_stack_profiles table only. Scraper fields are in 002; scoring
fields are in 003.

Revision ID: 004_tech_stack_profiles
Revises: 003_lead_scoring_fields
Create Date: 2026-07-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "004_tech_stack_profiles"
down_revision: Union[str, None] = "003_lead_scoring_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "tech_stack_profiles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "lead_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("leads.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,   # one profile per lead (upsert via DELETE+INSERT in task)
        ),
        sa.Column("cms", sa.String(100), nullable=True),
        sa.Column("frontend_framework", sa.String(100), nullable=True),
        sa.Column("hosting_provider", sa.String(100), nullable=True),
        sa.Column("ecommerce_platform", sa.String(100), nullable=True),
        sa.Column("analytics_tools", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column("detected_technologies", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column("is_outdated_signal", sa.Boolean(), default=False, nullable=False),
        sa.Column("scan_method", sa.String(20), default="wappalyzer", nullable=False),
        sa.Column("scan_error", sa.Text(), nullable=True),
        sa.Column("scanned_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_tech_stack_profiles_lead_id", "tech_stack_profiles", ["lead_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_tech_stack_profiles_lead_id", table_name="tech_stack_profiles")
    op.drop_table("tech_stack_profiles")

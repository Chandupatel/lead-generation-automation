"""Enable pg_trgm extension for fuzzy company name deduplication (PERF-001 fix)

Revision ID: 007_pg_trgm
Revises: 006_warm_lead_fields
Create Date: 2026-07-28
"""
from typing import Sequence, Union
from alembic import op

revision: str = "007_pg_trgm"
down_revision: Union[str, None] = "006_warm_lead_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Enable trigram extension for fast fuzzy string matching (PERF-001)
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    # GIN index on company_name for fast similarity() queries
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_leads_company_name_trgm "
        "ON leads USING GIN (lower(company_name) gin_trgm_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_leads_company_name_trgm")
    # Note: we intentionally do NOT drop pg_trgm extension as other
    # parts of the DB may use it.

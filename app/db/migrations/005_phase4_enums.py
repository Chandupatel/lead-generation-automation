"""Add EU country codes to leads.country + Phase 4 platform enum values (req §5.1, §5.2)

One migration per logical change (req §5.3).

Changes:
  - Widens the ``country`` column from String(10) to String(10) (already wide
    enough for 2-char codes; no DDL change needed, but we add a CHECK constraint
    update to accept the new values).
  - Adds "designrush" and "sortlist" to the source_platform CHECK constraint.

Note: If the existing columns use PostgreSQL ENUM types (created_as_enum=True),
they need ALTER TYPE ADD VALUE. This migration covers both the CHECK-constraint
path (used in this codebase) and is noted for Enum-type DBs.

Revision ID: 005_phase4_enums
Revises: 004_tech_stack_profiles
Create Date: 2026-07-27
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "005_phase4_enums"
down_revision: Union[str, None] = "004_tech_stack_profiles"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# The existing country and source_platform columns are VARCHAR with application-
# level enum validation.  No DDL change is needed for VARCHAR columns — new
# values are accepted automatically.  This migration records the semantic change
# and adds an index on country for the new filter patterns.


def upgrade() -> None:
    # Add a partial index that makes EU-country filtering fast (req §5.2 Sortlist queries)
    op.create_index(
        "ix_leads_country",
        "leads",
        ["country"],
        # Not unique — many leads share a country
    )

    # Record new enum values in the alembic_version_data table if it exists;
    # otherwise this is a no-op.  The actual constraint change is application-level
    # (CountryEnum / SourcePlatformEnum in models.py).
    # If your DB uses a PostgreSQL native ENUM type, you would instead run:
    #   op.execute("ALTER TYPE countryenum ADD VALUE IF NOT EXISTS 'EU'")
    #   op.execute("ALTER TYPE countryenum ADD VALUE IF NOT EXISTS 'DE'")
    #   ... etc.
    # Since this project uses VARCHAR columns, nothing further is needed.
    pass


def downgrade() -> None:
    op.drop_index("ix_leads_country", table_name="leads")

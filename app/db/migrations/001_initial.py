"""Initial database migration

Revision ID: 001_initial
Revises: 
Create Date: 2026-03-29
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "001_initial"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Leads
    op.create_table(
        "leads",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("company_name", sa.String(255), nullable=False),
        sa.Column("website_url", sa.String(500), nullable=False),
        sa.Column("website_domain", sa.String(255), nullable=False),
        sa.Column("country", sa.String(10), nullable=False),
        sa.Column("primary_email", sa.String(255), nullable=True),
        sa.Column("all_emails", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column("phone", sa.String(50), nullable=True),
        sa.Column("linkedin_url", sa.String(500), nullable=True),
        sa.Column("instagram_url", sa.String(500), nullable=True),
        sa.Column("source_platform", sa.String(20), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("employee_count_raw", sa.String(50), nullable=True),
        sa.Column("founded_year", sa.Integer(), nullable=True),
        sa.Column("services_offered", postgresql.ARRAY(sa.Text()), nullable=True),
        sa.Column("dedup_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("suppressed", sa.Boolean(), default=False, nullable=False),
        sa.Column("suppression_reason", sa.String(30), nullable=True),
        sa.Column("email_valid", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_leads_company_name", "leads", ["company_name"])
    op.create_index("ix_leads_website_domain", "leads", ["website_domain"])
    op.create_index("ix_leads_primary_email", "leads", ["primary_email"])
    op.create_index("ix_leads_dedup_hash", "leads", ["dedup_hash"])

    # Outreach Campaigns
    op.create_table(
        "outreach_campaigns",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("lead_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(20), default="new", nullable=False),
        sa.Column("current_step", sa.Integer(), default=0, nullable=False),
        sa.Column("last_contacted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_followup_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_campaigns_lead_id", "outreach_campaigns", ["lead_id"])
    op.create_index("ix_campaigns_status", "outreach_campaigns", ["status"])

    # Emails Sent
    op.create_table(
        "emails_sent",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("campaign_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("outreach_campaigns.id", ondelete="CASCADE"), nullable=False),
        sa.Column("lead_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("email_type", sa.String(20), nullable=False),
        sa.Column("subject", sa.String(200), nullable=False),
        sa.Column("body_hash", sa.String(64), nullable=False),
        sa.Column("message_id", sa.String(255), nullable=True, unique=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("open_count", sa.Integer(), default=0, nullable=False),
        sa.Column("click_count", sa.Integer(), default=0, nullable=False),
        sa.Column("bounced", sa.Boolean(), default=False, nullable=False),
        sa.Column("bounce_type", sa.String(10), nullable=True),
        sa.Column("soft_bounce_count", sa.Integer(), default=0, nullable=False),
        sa.Column("unsubscribed", sa.Boolean(), default=False, nullable=False),
        sa.Column("subject_variant", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_emails_sent_campaign_id", "emails_sent", ["campaign_id"])
    op.create_index("ix_emails_sent_message_id", "emails_sent", ["message_id"])

    # Email Replies
    op.create_table(
        "email_replies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("campaign_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("outreach_campaigns.id", ondelete="CASCADE"), nullable=False),
        sa.Column("lead_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("original_email_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("emails_sent.id"), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("raw_body", sa.Text(), nullable=False),
        sa.Column("sender_email", sa.String(255), nullable=True),
        sa.Column("ai_classification", sa.String(20), nullable=True),
        sa.Column("ai_confidence_score", sa.Float(), nullable=True),
        sa.Column("ai_rationale", sa.Text(), nullable=True),
        sa.Column("flagged_for_review", sa.Boolean(), default=False, nullable=False),
        sa.Column("handled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reply_sent", sa.Boolean(), default=False, nullable=False),
        sa.Column("gmail_thread_id", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    # Meetings
    op.create_table(
        "meetings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("lead_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("campaign_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("outreach_campaigns.id", ondelete="CASCADE"), nullable=False),
        sa.Column("calendly_event_id", sa.String(255), nullable=True, unique=True),
        sa.Column("calendly_event_uri", sa.Text(), nullable=True),
        sa.Column("invitee_uri", sa.Text(), nullable=True),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_minutes", sa.Integer(), default=15, nullable=False),
        sa.Column("status", sa.String(20), default="scheduled", nullable=False),
        sa.Column("meeting_url", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("briefing_sent", sa.Boolean(), default=False, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    # Suppression List
    op.create_table(
        "suppression_list",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("domain", sa.String(255), nullable=True),
        sa.Column("reason", sa.String(30), nullable=False),
        sa.Column("source", sa.String(100), default="system", nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("email", name="uq_suppression_email"),
    )
    op.create_index("ix_suppression_email", "suppression_list", ["email"])

    # Users
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("hashed_password", sa.String(255), nullable=False),
        sa.Column("full_name", sa.String(255), nullable=True),
        sa.Column("role", sa.String(30), default="read_only", nullable=False),
        sa.Column("is_active", sa.Boolean(), default=True, nullable=False),
        sa.Column("last_login", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )

    # Scraper Runs
    op.create_table(
        "scraper_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("platform", sa.String(20), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(20), default="running", nullable=False),
        sa.Column("leads_found", sa.Integer(), default=0, nullable=False),
        sa.Column("leads_new", sa.Integer(), default=0, nullable=False),
        sa.Column("leads_duplicate", sa.Integer(), default=0, nullable=False),
        sa.Column("emails_found", sa.Integer(), default=0, nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("pages_scraped", sa.Integer(), default=0, nullable=False),
    )

    # DLQ
    op.create_table(
        "dlq_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("task_name", sa.String(255), nullable=False),
        sa.Column("task_id", sa.String(255), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=False),
        sa.Column("retry_count", sa.Integer(), default=0, nullable=False),
        sa.Column("replayed", sa.Boolean(), default=False, nullable=False),
        sa.Column("replayed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_dlq_task_id", "dlq_items", ["task_id"])


def downgrade() -> None:
    op.drop_table("dlq_items")
    op.drop_table("scraper_runs")
    op.drop_table("users")
    op.drop_table("suppression_list")
    op.drop_table("meetings")
    op.drop_table("email_replies")
    op.drop_table("emails_sent")
    op.drop_table("outreach_campaigns")
    op.drop_table("leads")

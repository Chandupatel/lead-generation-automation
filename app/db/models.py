"""
app/db/models.py
Complete SQLAlchemy ORM models matching the data schema in the requirements.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum as PyEnum
from typing import List, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utc_now() -> datetime:
    return datetime.now(tz=timezone.utc)


class Base(DeclarativeBase):
    pass


# ── Enums ────────────────────────────────────────────────────────

class CountryEnum(str, PyEnum):
    USA = "USA"
    UK = "UK"
    # EU / individual EU countries added for Sortlist support (req §5.2)
    EU = "EU"    # generic EU (Sortlist default)
    DE = "DE"
    FR = "FR"
    NL = "NL"
    BE = "BE"
    ES = "ES"


class SourcePlatformEnum(str, PyEnum):
    YELP = "yelp"
    YELLOWPAGES = "yellowpages"
    CLUTCH = "clutch"
    GOODFIRMS = "goodfirms"
    TOPDEVELOPERS = "topdevelopers"
    DESIGNRUSH = "designrush"     # Phase 4
    SORTLIST = "sortlist"           # Phase 4 (EU marketplace)
    # toptal / arc_dev / gun_io intentionally omitted pending the scope
    # decision in req §2.6-2.8 — they are supply-side talent marketplaces.
    MANUAL = "manual"


class CampaignStatusEnum(str, PyEnum):
    NEW = "new"
    CONTACTED = "contacted"
    AWAITING_REPLY = "awaiting_reply"
    INTERESTED = "interested"
    NOT_INTERESTED = "not_interested"
    NEED_INFO = "need_info"
    MEETING_BOOKED = "meeting_booked"
    COLD = "cold"
    UNSUBSCRIBED = "unsubscribed"
    BOUNCED = "bounced"
    PAUSED = "paused"
    NEEDS_REVIEW = "needs_review"  # scored below threshold, awaiting human review (req §3.5)


class ReplyClassificationEnum(str, PyEnum):
    INTERESTED = "interested"
    NOT_INTERESTED = "not_interested"
    NEED_INFO = "need_info"
    OUT_OF_OFFICE = "out_of_office"
    REFERRAL = "referral"
    UNSUBSCRIBE = "unsubscribe"
    UNKNOWN = "unknown"


class MeetingStatusEnum(str, PyEnum):
    SCHEDULED = "scheduled"
    CONFIRMED = "confirmed"
    CANCELED = "canceled"
    COMPLETED = "completed"
    NO_SHOW = "no_show"


class EmailTypeEnum(str, PyEnum):
    INITIAL = "initial"
    FOLLOWUP_1 = "followup_1"
    FOLLOWUP_2 = "followup_2"
    FOLLOWUP_3 = "followup_3"
    RESPONSE = "response"
    MEETING_LINK = "meeting_link"


class SuppressionReasonEnum(str, PyEnum):
    UNSUBSCRIBED = "unsubscribed"
    HARD_BOUNCE = "hard_bounce"
    SPAM_COMPLAINT = "spam_complaint"
    MANUAL = "manual"
    NOT_INTERESTED = "not_interested"


class UserRoleEnum(str, PyEnum):
    ADMIN = "admin"
    CAMPAIGN_MANAGER = "campaign_manager"
    READ_ONLY = "read_only"
    API_SERVICE = "api_service"


# ── Models ───────────────────────────────────────────────────────

class Lead(Base):
    __tablename__ = "leads"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    company_name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    website_url: Mapped[str] = mapped_column(String(500), nullable=False)
    website_domain: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    country: Mapped[CountryEnum] = mapped_column(String(10), nullable=False)
    primary_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    all_emails: Mapped[Optional[List[str]]] = mapped_column(ARRAY(Text), nullable=True)
    phone: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    linkedin_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    instagram_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    source_platform: Mapped[SourcePlatformEnum] = mapped_column(String(20), nullable=False)
    source_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    employee_count_raw: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    founded_year: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    services_offered: Mapped[Optional[List[str]]] = mapped_column(ARRAY(Text), nullable=True)
    # Directory-sourced enrichment (req §2.9) — all nullable, backward compatible
    hourly_rate_range: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    min_project_size: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    tech_specializations: Mapped[Optional[List[str]]] = mapped_column(ARRAY(Text), nullable=True)
    team_size_range: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    # Lead quality scoring (req §3.4) — all nullable; populated by LeadScorer
    quality_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    quality_score_breakdown: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    quality_tier: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    scored_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Also add rating/review_count populated by new scrapers (goodfirms etc.)
    rating: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    review_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # Phase 5 — warm lead fields (case-study research workflow)
    warm_lead: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    manual_research_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    dedup_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    suppressed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    suppression_reason: Mapped[Optional[SuppressionReasonEnum]] = mapped_column(
        String(30), nullable=True
    )
    email_valid: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    # Relationships
    tech_stack: Mapped[Optional["TechStackProfile"]] = relationship(
        "TechStackProfile", back_populates=None, uselist=False,
        cascade="all, delete-orphan",
        primaryjoin="Lead.id == foreign(TechStackProfile.lead_id)",
    )
    campaigns: Mapped[List["OutreachCampaign"]] = relationship(
        back_populates="lead", cascade="all, delete-orphan"
    )
    emails_sent: Mapped[List["EmailSent"]] = relationship(
        back_populates="lead", cascade="all, delete-orphan"
    )
    replies: Mapped[List["EmailReply"]] = relationship(
        back_populates="lead", cascade="all, delete-orphan"
    )
    meetings: Mapped[List["Meeting"]] = relationship(
        back_populates="lead", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Lead {self.company_name} ({self.country})>"


class OutreachCampaign(Base):
    __tablename__ = "outreach_campaigns"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[CampaignStatusEnum] = mapped_column(
        String(20), default=CampaignStatusEnum.NEW, nullable=False, index=True
    )
    current_step: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_contacted_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_followup_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    # Relationships
    lead: Mapped["Lead"] = relationship(back_populates="campaigns")
    emails: Mapped[List["EmailSent"]] = relationship(
        back_populates="campaign", cascade="all, delete-orphan"
    )
    replies: Mapped[List["EmailReply"]] = relationship(
        back_populates="campaign", cascade="all, delete-orphan"
    )
    meeting: Mapped[Optional["Meeting"]] = relationship(
        back_populates="campaign", uselist=False
    )

    def __repr__(self) -> str:
        return f"<Campaign {self.id} status={self.status}>"


class EmailSent(Base):
    __tablename__ = "emails_sent"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    campaign_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("outreach_campaigns.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leads.id", ondelete="CASCADE"), nullable=False
    )
    email_type: Mapped[EmailTypeEnum] = mapped_column(String(20), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    body_hash: Mapped[str] = mapped_column(String(64), nullable=False)  # SHA-256 of body
    message_id: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True, unique=True, index=True
    )  # RFC 2822 Message-ID for thread tracking
    sent_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    open_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    click_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bounced: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    bounce_type: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)  # hard | soft
    soft_bounce_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    unsubscribed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    subject_variant: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # A/B variant 1-5
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    # Relationships
    campaign: Mapped["OutreachCampaign"] = relationship(back_populates="emails")
    lead: Mapped["Lead"] = relationship(back_populates="emails_sent")

    def __repr__(self) -> str:
        return f"<EmailSent {self.email_type} to lead={self.lead_id}>"


class EmailReply(Base):
    __tablename__ = "email_replies"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    campaign_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("outreach_campaigns.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leads.id", ondelete="CASCADE"), nullable=False
    )
    original_email_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("emails_sent.id"), nullable=True
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    raw_body: Mapped[str] = mapped_column(Text, nullable=False)
    sender_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    ai_classification: Mapped[Optional[ReplyClassificationEnum]] = mapped_column(
        String(20), nullable=True
    )
    ai_confidence_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    ai_rationale: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    flagged_for_review: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    handled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reply_sent: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    gmail_thread_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    # Relationships
    campaign: Mapped["OutreachCampaign"] = relationship(back_populates="replies")
    lead: Mapped["Lead"] = relationship(back_populates="replies")

    def __repr__(self) -> str:
        return f"<EmailReply classification={self.ai_classification}>"


class Meeting(Base):
    __tablename__ = "meetings"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leads.id", ondelete="CASCADE"), nullable=False
    )
    campaign_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("outreach_campaigns.id", ondelete="CASCADE"),
        nullable=False,
    )
    calendly_event_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, unique=True)
    calendly_event_uri: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    invitee_uri: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    scheduled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_minutes: Mapped[int] = mapped_column(Integer, default=15, nullable=False)
    status: Mapped[MeetingStatusEnum] = mapped_column(
        String(20), default=MeetingStatusEnum.SCHEDULED, nullable=False
    )
    meeting_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    briefing_sent: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    # Relationships
    lead: Mapped["Lead"] = relationship(back_populates="meetings")
    campaign: Mapped["OutreachCampaign"] = relationship(back_populates="meeting")

    def __repr__(self) -> str:
        return f"<Meeting {self.status} at {self.scheduled_at}>"


class SuppressionList(Base):
    __tablename__ = "suppression_list"
    __table_args__ = (UniqueConstraint("email", name="uq_suppression_email"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    domain: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    reason: Mapped[SuppressionReasonEnum] = mapped_column(String(30), nullable=False)
    source: Mapped[str] = mapped_column(String(100), default="system", nullable=False)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    def __repr__(self) -> str:
        return f"<Suppression {self.email} reason={self.reason}>"


class User(Base):
    """Internal users for the admin/API."""
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    role: Mapped[UserRoleEnum] = mapped_column(
        String(30), default=UserRoleEnum.READ_ONLY, nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_login: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    def __repr__(self) -> str:
        return f"<User {self.email} role={self.role}>"


class ScraperRun(Base):
    """Audit log for each scraper execution."""
    __tablename__ = "scraper_runs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    platform: Mapped[str] = mapped_column(String(20), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="running", nullable=False)
    leads_found: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    leads_new: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    leads_duplicate: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    emails_found: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    pages_scraped: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    def __repr__(self) -> str:
        return f"<ScraperRun {self.platform} {self.status}>"


class DLQItem(Base):
    """Dead Letter Queue — failed tasks after all retries."""
    __tablename__ = "dlq_items"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    task_name: Mapped[str] = mapped_column(String(255), nullable=False)
    task_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    payload: Mapped[str] = mapped_column(Text, nullable=False)  # JSON
    error_message: Mapped[str] = mapped_column(Text, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    replayed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    replayed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    def __repr__(self) -> str:
        return f"<DLQItem {self.task_name} retries={self.retry_count}>"


class TechStackProfile(Base):
    """
    Detected technology stack for a lead's website — req §4.5.

    One-to-one with Lead (a lead can only have one current stack profile;
    re-scanning overwrites the existing row via upsert in the task).
    """
    __tablename__ = "tech_stack_profiles"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("leads.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,   # one profile per lead
        index=True,
    )
    cms: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    frontend_framework: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    hosting_provider: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    ecommerce_platform: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    analytics_tools: Mapped[Optional[List[str]]] = mapped_column(ARRAY(Text), nullable=True)
    detected_technologies: Mapped[Optional[List[str]]] = mapped_column(ARRAY(Text), nullable=True)
    is_outdated_signal: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    scan_method: Mapped[str] = mapped_column(String(20), default="wappalyzer", nullable=False)
    scan_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    scanned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )

    def __repr__(self) -> str:
        return f"<TechStackProfile lead={self.lead_id} cms={self.cms}>"

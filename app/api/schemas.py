"""
app/api/schemas.py
All Pydantic v2 schemas for API request validation and response serialization.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, EmailStr, Field, HttpUrl, field_validator


# ── Auth ─────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int  # seconds


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12)
    full_name: Optional[str] = None
    role: str = "read_only"


class UserResponse(BaseModel):
    id: uuid.UUID
    email: str
    full_name: Optional[str]
    role: str
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


# ── Leads ────────────────────────────────────────────────────────

class LeadCreate(BaseModel):
    company_name: str = Field(min_length=1, max_length=255)
    website_url: str = Field(min_length=5)
    country: str = Field(pattern="^(USA|UK)$")
    primary_email: Optional[EmailStr] = None
    phone: Optional[str] = None
    linkedin_url: Optional[str] = None
    instagram_url: Optional[str] = None
    source_platform: str = "manual"
    employee_count_raw: Optional[str] = None
    founded_year: Optional[int] = Field(None, ge=1900, le=2030)
    services_offered: Optional[List[str]] = None


class LeadStatusUpdate(BaseModel):
    status: str = Field(
        pattern="^(new|contacted|awaiting_reply|interested|not_interested|"
                "need_info|meeting_booked|cold|unsubscribed|bounced|paused)$"
    )
    notes: Optional[str] = None


class LeadSuppressRequest(BaseModel):
    reason: str = Field(pattern="^(manual|not_interested|spam_complaint|hard_bounce|unsubscribed)$")
    notes: Optional[str] = None


class LeadResponse(BaseModel):
    id: uuid.UUID
    company_name: str
    website_url: str
    website_domain: str
    country: str
    primary_email: Optional[str]
    phone: Optional[str]
    linkedin_url: Optional[str]
    instagram_url: Optional[str]
    source_platform: str
    employee_count_raw: Optional[str]
    founded_year: Optional[int]
    services_offered: Optional[List[str]]
    suppressed: bool
    suppression_reason: Optional[str]
    email_valid: Optional[bool]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class LeadListResponse(BaseModel):
    items: List[LeadResponse]
    total: int
    page: int
    page_size: int
    pages: int


# ── Campaigns ────────────────────────────────────────────────────

class CampaignResponse(BaseModel):
    id: uuid.UUID
    lead_id: uuid.UUID
    status: str
    current_step: int
    last_contacted_at: Optional[datetime]
    next_followup_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class CampaignDetailResponse(BaseModel):
    campaign: CampaignResponse
    lead: LeadResponse
    emails_sent: List[EmailSentResponse]
    replies: List[EmailReplyResponse]
    meeting: Optional[MeetingResponse]


class CampaignStartRequest(BaseModel):
    lead_ids: Optional[List[uuid.UUID]] = None  # None = use next batch from queue
    limit: int = Field(default=20, ge=1, le=50)


# ── Emails ───────────────────────────────────────────────────────

class EmailSentResponse(BaseModel):
    id: uuid.UUID
    email_type: str
    subject: str
    sent_at: Optional[datetime]
    open_count: int
    bounced: bool
    unsubscribed: bool
    subject_variant: Optional[int]

    model_config = {"from_attributes": True}


class EmailReplyResponse(BaseModel):
    id: uuid.UUID
    received_at: datetime
    sender_email: Optional[str]
    ai_classification: Optional[str]
    ai_confidence_score: Optional[float]
    ai_rationale: Optional[str]
    flagged_for_review: bool
    reply_sent: bool
    handled_at: Optional[datetime]

    model_config = {"from_attributes": True}


# ── Meetings ─────────────────────────────────────────────────────

class MeetingResponse(BaseModel):
    id: uuid.UUID
    lead_id: uuid.UUID
    calendly_event_id: Optional[str]
    scheduled_at: Optional[datetime]
    duration_minutes: int
    status: str
    meeting_url: Optional[str]
    notes: Optional[str]
    briefing_sent: bool
    created_at: datetime

    model_config = {"from_attributes": True}


# ── Analytics ────────────────────────────────────────────────────

class AnalyticsOverview(BaseModel):
    total_leads: int
    leads_with_email: int
    campaigns_active: int
    campaigns_interested: int
    campaigns_cold: int
    emails_sent_total: int
    emails_opened_total: int
    emails_replied_total: int
    meetings_booked_total: int
    open_rate_pct: float
    reply_rate_pct: float
    meeting_rate_pct: float
    bounce_rate_pct: float
    unsubscribe_rate_pct: float


class FunnelDataPoint(BaseModel):
    date: str
    sent: int
    opened: int
    replied: int
    interested: int
    meetings: int


class FunnelResponse(BaseModel):
    data: List[FunnelDataPoint]
    start_date: str
    end_date: str


class ScraperStatus(BaseModel):
    platform: str
    last_run_at: Optional[datetime]
    last_run_status: Optional[str]
    leads_scraped_today: int
    leads_scraped_total: int
    emails_found_total: int


# ── Scraper ──────────────────────────────────────────────────────

class ScraperRunRequest(BaseModel):
    platform: str = Field(pattern="^(yelp|clutch|yellowpages|all)$")
    country: str = Field(default="USA", pattern="^(USA|UK)$")


class ScraperRunResponse(BaseModel):
    task_id: str
    platform: str
    country: str
    message: str


# ── Webhooks ─────────────────────────────────────────────────────

class CalendlyWebhookPayload(BaseModel):
    event: str
    payload: Dict[str, Any]


class GmailPubSubMessage(BaseModel):
    message: Dict[str, Any]
    subscription: str


# ── Unsubscribe ──────────────────────────────────────────────────

class UnsubscribeRequest(BaseModel):
    token: str
    lid: str  # lead_id


# ── DLQ ──────────────────────────────────────────────────────────

class DLQItemResponse(BaseModel):
    id: uuid.UUID
    task_name: str
    task_id: str
    error_message: str
    retry_count: int
    replayed: bool
    created_at: datetime
    expires_at: datetime

    model_config = {"from_attributes": True}


class DLQReplayRequest(BaseModel):
    item_ids: Optional[List[uuid.UUID]] = None  # None = replay all


# ── Generic ──────────────────────────────────────────────────────

class MessageResponse(BaseModel):
    message: str
    success: bool = True


class PaginationParams(BaseModel):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=200)

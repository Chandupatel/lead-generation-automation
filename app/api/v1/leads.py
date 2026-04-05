"""
app/api/v1/leads.py
Lead management endpoints: list, create, get, update status,
suppress, GDPR data deletion.
"""
from __future__ import annotations

import math
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, Pagination, require_permission
from app.api.schemas import (
    LeadCreate,
    LeadListResponse,
    LeadResponse,
    LeadStatusUpdate,
    LeadSuppressRequest,
    MessageResponse,
)
from app.db.models import (
    CampaignStatusEnum,
    CountryEnum,
    Lead,
    OutreachCampaign,
    SourcePlatformEnum,
    SuppressionReasonEnum,
)
from app.db.session import get_db
from app.modules.scraper.email_extractor import extract_emails_from_website
from app.modules.scraper.lead_service import compute_dedup_hash, extract_domain

router = APIRouter(prefix="/leads", tags=["Leads"])


@router.get("", response_model=LeadListResponse)
async def list_leads(
    user: CurrentUser,
    pagination: Pagination,
    db: AsyncSession = Depends(get_db),
    country: Optional[str] = Query(None, pattern="^(USA|UK)$"),
    source: Optional[str] = Query(None),
    has_email: Optional[bool] = Query(None),
    suppressed: Optional[bool] = Query(None),
    search: Optional[str] = Query(None, max_length=100),
    campaign_status: Optional[str] = Query(None),
):
    """List leads with filtering and pagination."""
    query = select(Lead)

    if country:
        query = query.where(Lead.country == country)
    if source:
        query = query.where(Lead.source_platform == source)
    if has_email is not None:
        if has_email:
            query = query.where(Lead.primary_email.isnot(None))
        else:
            query = query.where(Lead.primary_email.is_(None))
    if suppressed is not None:
        query = query.where(Lead.suppressed == suppressed)
    if search:
        pattern = f"%{search}%"
        query = query.where(
            or_(
                Lead.company_name.ilike(pattern),
                Lead.primary_email.ilike(pattern),
                Lead.website_domain.ilike(pattern),
            )
        )
    if campaign_status:
        query = query.join(
            OutreachCampaign, OutreachCampaign.lead_id == Lead.id
        ).where(OutreachCampaign.status == campaign_status)

    total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0

    query = query.order_by(Lead.created_at.desc()).offset(
        pagination["offset"]
    ).limit(pagination["page_size"])

    result = await db.execute(query)
    leads = list(result.scalars().all())

    return LeadListResponse(
        items=leads,
        total=total,
        page=pagination["page"],
        page_size=pagination["page_size"],
        pages=math.ceil(total / pagination["page_size"]) if total else 0,
    )


@router.post("", response_model=LeadResponse, status_code=status.HTTP_201_CREATED)
async def create_lead(
    body: LeadCreate,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(require_permission("leads:write")),
):
    """Manually create a lead."""
    domain = extract_domain(body.website_url)
    dedup_hash = compute_dedup_hash(domain, str(body.primary_email) if body.primary_email else None)

    existing = await db.scalar(select(Lead).where(Lead.dedup_hash == dedup_hash))
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Lead already exists (duplicate domain/email)",
        )

    lead = Lead(
        company_name=body.company_name,
        website_url=body.website_url,
        website_domain=domain,
        country=body.country,
        primary_email=str(body.primary_email) if body.primary_email else None,
        phone=body.phone,
        linkedin_url=body.linkedin_url,
        instagram_url=body.instagram_url,
        source_platform=body.source_platform,
        employee_count_raw=body.employee_count_raw,
        founded_year=body.founded_year,
        services_offered=body.services_offered or [],
        dedup_hash=dedup_hash,
    )
    db.add(lead)
    await db.flush()

    # Auto-create campaign
    campaign = OutreachCampaign(lead_id=lead.id, status=CampaignStatusEnum.NEW)
    db.add(campaign)
    await db.flush()

    return lead


@router.get("/{lead_id}", response_model=LeadResponse)
async def get_lead(
    lead_id: uuid.UUID,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Get a single lead by ID."""
    lead = await db.get(Lead, lead_id)
    if not lead:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lead not found")
    return lead


@router.put("/{lead_id}/status", response_model=MessageResponse)
async def update_lead_campaign_status(
    lead_id: uuid.UUID,
    body: LeadStatusUpdate,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(require_permission("campaigns:write")),
):
    """Update the campaign status for a lead."""
    campaign = await db.scalar(
        select(OutreachCampaign)
        .where(OutreachCampaign.lead_id == lead_id)
        .order_by(OutreachCampaign.created_at.desc())
        .limit(1)
    )
    if not campaign:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No campaign for this lead")

    try:
        campaign.status = CampaignStatusEnum(body.status)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid status: {body.status}")

    return MessageResponse(message=f"Campaign status updated to {body.status}")


@router.post("/{lead_id}/suppress", response_model=MessageResponse)
async def suppress_lead(
    lead_id: uuid.UUID,
    body: LeadSuppressRequest,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(require_permission("leads:write")),
):
    """Add a lead to the suppression list."""
    lead = await db.get(Lead, lead_id)
    if not lead:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lead not found")

    if lead.suppressed:
        return MessageResponse(message="Lead is already suppressed")

    try:
        reason = SuppressionReasonEnum(body.reason)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid suppression reason")

    lead.suppressed = True
    lead.suppression_reason = reason

    if lead.primary_email:
        from app.modules.email_agent.deliverability import add_to_suppression_list
        await add_to_suppression_list(db, lead.primary_email, reason, body.notes)

    # Halt campaigns
    from datetime import datetime, timezone
    await db.execute(
        update(OutreachCampaign)
        .where(OutreachCampaign.lead_id == lead_id)
        .values(status=CampaignStatusEnum.UNSUBSCRIBED)
    )

    return MessageResponse(message=f"Lead suppressed. Reason: {body.reason}")


@router.delete("/{lead_id}", response_model=MessageResponse)
async def delete_lead(
    lead_id: uuid.UUID,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(require_permission("*")),  # Admin only
):
    """
    GDPR data deletion: permanently remove lead and all related data.
    Required by GDPR Article 17 (Right to Erasure).
    """
    lead = await db.get(Lead, lead_id)
    if not lead:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Lead not found")

    # Add email to suppression list before deletion
    if lead.primary_email:
        from app.modules.email_agent.deliverability import add_to_suppression_list
        await add_to_suppression_list(
            db, lead.primary_email, SuppressionReasonEnum.MANUAL,
            notes="GDPR erasure request"
        )

    await db.delete(lead)  # Cascades to campaigns, emails, replies, meetings

    from app.modules.sheets.sync import queue_sheets_sync
    await queue_sheets_sync("all_leads")

    return MessageResponse(message="Lead and all associated data permanently deleted (GDPR compliant)")

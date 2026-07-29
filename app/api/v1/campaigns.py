"""
app/api/v1/campaigns.py
Campaign management, scraper control, analytics, and admin endpoints.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import CurrentUser, Pagination, require_permission
from app.api.schemas import (
    CaseStudyResearchRequest,
    CaseStudyResearchResponse,
    AnalyticsOverview,
    CampaignDetailResponse,
    CampaignResponse,
    CampaignStartRequest,
    DLQItemResponse,
    DLQReplayRequest,
    FunnelDataPoint,
    FunnelResponse,
    MessageResponse,
    ScraperRunRequest,
    ScraperRunResponse,
    ScraperStatus,
)
from app.db.models import (
    CampaignStatusEnum,
    DLQItem,
    EmailReply,
    EmailSent,
    Lead,
    Meeting,
    OutreachCampaign,
    ScraperRun,
)
from app.db.session import get_db

router = APIRouter(tags=["Campaigns"])


# ── Campaign Routes ───────────────────────────────────────────────

campaigns_router = APIRouter(prefix="/campaigns")


@campaigns_router.get("", response_model=list[CampaignResponse])
async def list_campaigns(
    user: CurrentUser,
    pagination: Pagination,
    db: AsyncSession = Depends(get_db),
    campaign_status: Optional[str] = Query(None),
):
    """List all campaigns with optional status filter."""
    query = select(OutreachCampaign).order_by(OutreachCampaign.updated_at.desc())
    if campaign_status:
        query = query.where(OutreachCampaign.status == campaign_status)
    query = query.offset(pagination["offset"]).limit(pagination["page_size"])
    result = await db.execute(query)
    return list(result.scalars().all())


@campaigns_router.get("/{campaign_id}", response_model=CampaignDetailResponse)
async def get_campaign_detail(
    campaign_id: uuid.UUID,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Get full campaign detail including email thread and replies."""
    result = await db.execute(
        select(OutreachCampaign)
        .options(
            selectinload(OutreachCampaign.lead),
            selectinload(OutreachCampaign.emails),
            selectinload(OutreachCampaign.replies),
            selectinload(OutreachCampaign.meeting),
        )
        .where(OutreachCampaign.id == campaign_id)
    )
    campaign = result.scalar_one_or_none()
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")

    return CampaignDetailResponse(
        campaign=campaign,
        lead=campaign.lead,
        emails_sent=campaign.emails or [],
        replies=campaign.replies or [],
        meeting=campaign.meeting,
    )


@campaigns_router.post("/start", response_model=MessageResponse)
async def start_campaign_batch(
    body: CampaignStartRequest,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(require_permission("campaigns:write")),
):
    """Manually trigger a batch of initial outreach emails."""
    from app.workers.tasks.email_tasks import process_initial_emails_task
    task = process_initial_emails_task.apply_async()
    return MessageResponse(message=f"Campaign batch started. Task ID: {task.id}")


@campaigns_router.post("/{campaign_id}/pause", response_model=MessageResponse)
async def pause_campaign(
    campaign_id: uuid.UUID,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(require_permission("campaigns:write")),
):
    """Pause an active campaign."""
    campaign = await db.get(OutreachCampaign, campaign_id)
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")

    campaign.status = CampaignStatusEnum.PAUSED
    campaign.updated_at = datetime.now(tz=timezone.utc)
    return MessageResponse(message="Campaign paused")


@campaigns_router.post("/{campaign_id}/resume", response_model=MessageResponse)
async def resume_campaign(
    campaign_id: uuid.UUID,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(require_permission("campaigns:write")),
):
    """Resume a paused campaign."""
    campaign = await db.get(OutreachCampaign, campaign_id)
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")
    if campaign.status != CampaignStatusEnum.PAUSED:
        raise HTTPException(status_code=400, detail="Campaign is not paused")

    campaign.status = CampaignStatusEnum.AWAITING_REPLY
    campaign.updated_at = datetime.now(tz=timezone.utc)
    return MessageResponse(message="Campaign resumed")


# ── Scraper Routes ────────────────────────────────────────────────

scraper_router = APIRouter(prefix="/scraper")


@scraper_router.post("/run", response_model=ScraperRunResponse)
async def trigger_scraper(
    body: ScraperRunRequest,
    user: CurrentUser,
    _: None = Depends(require_permission("*")),
):
    """Admin only: manually trigger a scraper run for a platform."""
    from app.workers.tasks.scraping_tasks import run_scraper_task

    if body.platform == "all":
        for platform in ["yelp", "clutch", "yellowpages"]:
            run_scraper_task.apply_async(args=[platform, body.country])
        return ScraperRunResponse(
            task_id="multiple",
            platform="all",
            country=body.country,
            message="All scrapers started",
        )

    task = run_scraper_task.apply_async(args=[body.platform, body.country])
    return ScraperRunResponse(
        task_id=task.id,
        platform=body.platform,
        country=body.country,
        message=f"Scraper started for {body.platform} / {body.country}",
    )


@scraper_router.get("/status", response_model=list[ScraperStatus])
async def get_scraper_status(
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Get last run status and aggregate stats for all scrapers."""
    statuses = []
    today_start = datetime.now(tz=timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    for platform in ["yelp", "clutch", "yellowpages"]:
        last_run = await db.scalar(
            select(ScraperRun)
            .where(ScraperRun.platform == platform)
            .order_by(ScraperRun.started_at.desc())
            .limit(1)
        )
        today_leads = await db.scalar(
            select(func.sum(ScraperRun.leads_new))
            .where(ScraperRun.platform == platform, ScraperRun.started_at >= today_start)
        ) or 0
        total_leads = await db.scalar(
            select(func.sum(ScraperRun.leads_new)).where(ScraperRun.platform == platform)
        ) or 0
        total_emails = await db.scalar(
            select(func.sum(ScraperRun.emails_found)).where(ScraperRun.platform == platform)
        ) or 0

        statuses.append(ScraperStatus(
            platform=platform,
            last_run_at=last_run.started_at if last_run else None,
            last_run_status=last_run.status if last_run else None,
            leads_scraped_today=int(today_leads),
            leads_scraped_total=int(total_leads),
            emails_found_total=int(total_emails),
        ))

    return statuses


# ── Analytics Routes ──────────────────────────────────────────────

analytics_router = APIRouter(prefix="/analytics")


@analytics_router.get("/overview", response_model=AnalyticsOverview)
async def get_analytics_overview(
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Return high-level campaign KPIs across all time."""
    total_leads = await db.scalar(select(func.count(Lead.id))) or 0
    leads_with_email = await db.scalar(
        select(func.count(Lead.id)).where(Lead.primary_email.isnot(None))
    ) or 0

    async def campaign_count(s: CampaignStatusEnum) -> int:
        return await db.scalar(
            select(func.count(OutreachCampaign.id)).where(OutreachCampaign.status == s)
        ) or 0

    active = await campaign_count(CampaignStatusEnum.AWAITING_REPLY)
    interested = await campaign_count(CampaignStatusEnum.INTERESTED)
    cold = await campaign_count(CampaignStatusEnum.COLD)

    sent_total = await db.scalar(select(func.count(EmailSent.id))) or 0
    opened_total = await db.scalar(
        select(func.count(EmailSent.id)).where(EmailSent.open_count > 0)
    ) or 0
    replied_total = await db.scalar(select(func.count(EmailReply.id))) or 0
    meetings_total = await db.scalar(select(func.count(Meeting.id))) or 0
    bounced_total = await db.scalar(
        select(func.count(EmailSent.id)).where(EmailSent.bounced.is_(True))
    ) or 0
    unsub_total = await db.scalar(
        select(func.count(EmailSent.id)).where(EmailSent.unsubscribed.is_(True))
    ) or 0

    def pct(n: int, d: int) -> float:
        return round(n / d * 100, 2) if d else 0.0

    return AnalyticsOverview(
        total_leads=total_leads,
        leads_with_email=leads_with_email,
        campaigns_active=active,
        campaigns_interested=interested,
        campaigns_cold=cold,
        emails_sent_total=sent_total,
        emails_opened_total=opened_total,
        emails_replied_total=replied_total,
        meetings_booked_total=meetings_total,
        open_rate_pct=pct(opened_total, sent_total),
        reply_rate_pct=pct(replied_total, sent_total),
        meeting_rate_pct=pct(meetings_total, sent_total),
        bounce_rate_pct=pct(bounced_total, sent_total),
        unsubscribe_rate_pct=pct(unsub_total, sent_total),
    )


@analytics_router.get("/funnel", response_model=FunnelResponse)
async def get_funnel(
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    days: int = Query(default=30, ge=1, le=90),
):
    """Return day-by-day campaign funnel data for the last N days."""
    from datetime import date
    today = datetime.now(tz=timezone.utc).date()
    data = []

    for i in range(days - 1, -1, -1):
        day = today - timedelta(days=i)
        d_start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        d_end = d_start + timedelta(days=1)

        sent = await db.scalar(
            select(func.count(EmailSent.id)).where(
                EmailSent.sent_at >= d_start, EmailSent.sent_at < d_end
            )
        ) or 0
        opened = await db.scalar(
            select(func.count(EmailSent.id)).where(
                EmailSent.sent_at >= d_start,
                EmailSent.sent_at < d_end,
                EmailSent.open_count > 0,
            )
        ) or 0
        replied = await db.scalar(
            select(func.count(EmailReply.id)).where(
                EmailReply.received_at >= d_start, EmailReply.received_at < d_end
            )
        ) or 0
        interested_count = await db.scalar(
            select(func.count(EmailReply.id)).where(
                EmailReply.received_at >= d_start,
                EmailReply.received_at < d_end,
                EmailReply.ai_classification == "interested",
            )
        ) or 0
        mtgs = await db.scalar(
            select(func.count(Meeting.id)).where(
                Meeting.created_at >= d_start, Meeting.created_at < d_end
            )
        ) or 0

        data.append(FunnelDataPoint(
            date=day.isoformat(),
            sent=sent,
            opened=opened,
            replied=replied,
            interested=interested_count,
            meetings=mtgs,
        ))

    return FunnelResponse(
        data=data,
        start_date=(today - timedelta(days=days - 1)).isoformat(),
        end_date=today.isoformat(),
    )


# ── Admin Routes ──────────────────────────────────────────────────

admin_router = APIRouter(prefix="/admin")


@admin_router.get("/dlq", response_model=list[DLQItemResponse])
async def list_dlq_items(
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(require_permission("*")),
):
    """Admin only: list all unresolved Dead Letter Queue items."""
    result = await db.execute(
        select(DLQItem)
        .where(DLQItem.replayed.is_(False))
        .order_by(DLQItem.created_at.desc())
        .limit(100)
    )
    return list(result.scalars().all())


@admin_router.post("/dlq/replay", response_model=MessageResponse)
async def replay_dlq(
    body: DLQReplayRequest,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(require_permission("*")),
):
    """Admin only: replay all (or specific) DLQ items."""
    import json as _json
    from app.workers.celery_app import celery_app as _celery

    query = select(DLQItem).where(DLQItem.replayed.is_(False))
    if body.item_ids:
        query = query.where(DLQItem.id.in_(body.item_ids))

    result = await db.execute(query)
    items = result.scalars().all()
    replayed = 0

    for item in items:
        try:
            payload = _json.loads(item.payload)
            _celery.send_task(item.task_name, kwargs=payload)
            item.replayed = True
            item.replayed_at = datetime.now(tz=timezone.utc)
            replayed += 1
        except Exception as e:
            logger_msg = f"DLQ replay failed for {item.task_name}: {e}"

    return MessageResponse(message=f"Replayed {replayed} DLQ item(s)")




@admin_router.post("/research/case-study", response_model=CaseStudyResearchResponse)
async def trigger_case_study_research(
    body: CaseStudyResearchRequest,
    user: CurrentUser,
    _: None = Depends(require_permission("*")),   # Admin only
):
    """
    Phase 5 — trigger on-demand case-study research for Toptal / Arc.dev / Gun.io.

    Extracts client company names from public case-study pages and saves them as
    warm leads (warm_lead=True, status=NEEDS_REVIEW). A human must review and
    promote each lead before any email is sent.

    This endpoint is admin-only and not on the automated beat schedule because:
    - Case-study pages update infrequently (monthly at best)
    - Results require human enrichment (website, email, country verification)
    - Volume is low (tens of leads, not hundreds)

    See docs/decisions/ADR-001-talent-marketplaces-descoped.md for full rationale.
    """
    from app.workers.tasks.research_tasks import run_case_study_research_task
    task = run_case_study_research_task.apply_async(
        kwargs={
            "platforms": body.platforms,
            "country": body.country,
        }
    )
    platforms = body.platforms or ["toptal", "arc_dev", "gun_io"]
    return CaseStudyResearchResponse(
        task_id=task.id,
        message=(
            f"Case-study research started for: {', '.join(platforms)}. "
            f"Results will land in NEEDS_REVIEW for human review."
        ),
        platforms=platforms,
    )

@admin_router.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)):
    """System health check — verifies DB and Redis connectivity."""
    from app.core.config import settings as cfg

    checks: dict = {}

    # DB check
    try:
        await db.scalar(select(func.count(Lead.id)))
        checks["database"] = "ok"
    except Exception as e:
        checks["database"] = f"error: {str(e)[:80]}"

    # Redis check
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(cfg.REDIS_URL)
        await r.ping()
        await r.aclose()
        checks["redis"] = "ok"
    except Exception as e:
        checks["redis"] = f"error: {str(e)[:80]}"

    all_ok = all(v == "ok" for v in checks.values())
    return {"status": "healthy" if all_ok else "degraded", "checks": checks}

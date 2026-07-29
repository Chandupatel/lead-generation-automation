"""
app/workers/tasks/enrichment_tasks.py
Celery tasks for lead enrichment — Phase 3 tech stack detection (req §4.6).

Pipeline position (req §5.6):
  Scrape → Dedup/MX validate → Tech Stack Detection → Lead Scoring
  → (score >= threshold) → email pipeline
  → (score < threshold)  → status = needs_review

This module runs BEFORE scoring so that the tech-stack signal is available
when LeadScorer._score_tech_stack() is called.  The beat schedule and the
post-scrape chain in scraping_tasks.py are updated accordingly.
"""
from __future__ import annotations

import asyncio
import uuid as _uuid_mod
from datetime import datetime, timezone

from celery import shared_task
from celery.utils.log import get_task_logger

from app.core.config import settings

logger = get_task_logger(__name__)


@shared_task(
    bind=True,
    name="app.workers.tasks.enrichment_tasks.detect_tech_stack_task",
    queue="enrichment",
    max_retries=2,
    default_retry_delay=120,
    soft_time_limit=600,
    time_limit=700,
)
def detect_tech_stack_task(self, lead_id: str) -> dict:
    """
    Detect tech stack for a single lead and persist a TechStackProfile row.

    Upserts: if a row already exists for this lead_id it is replaced, so
    re-scanning always produces fresh data.

    Called from:
      - The post-scrape chain (scraping_tasks → enrichment → scoring → sheets)
      - The batch task `scan_unscanned_leads_task` (beat schedule)
      - Directly via API for manual re-scans (Phase 4+ optional)
    """
    async def _run() -> dict:
        from sqlalchemy import delete, select
        from app.db.models import Lead, TechStackProfile
        from app.db.session import get_db_context
        from app.modules.enrichment.tech_stack import TechStackDetector

        lead_uuid = _uuid_mod.UUID(lead_id)

        async with get_db_context() as db:
            lead = await db.get(Lead, lead_uuid)
            if not lead:
                return {"error": "lead_not_found", "lead_id": lead_id}
            if not lead.website_url:
                return {"error": "no_website_url", "lead_id": lead_id}
            url = lead.website_url

        detector = TechStackDetector()
        result = await detector.detect(url)

        async with get_db_context() as db:
            # Upsert — delete any existing profile first (simpler than ON CONFLICT
            # with ARRAY columns across DB versions).
            await db.execute(
                delete(TechStackProfile).where(TechStackProfile.lead_id == lead_uuid)
            )

            profile = TechStackProfile(
                lead_id=lead_uuid,
                cms=result.cms,
                frontend_framework=result.frontend_framework,
                hosting_provider=result.hosting_provider,
                ecommerce_platform=result.ecommerce_platform,
                analytics_tools=result.analytics_tools or [],
                detected_technologies=result.detected_technologies or [],
                is_outdated_signal=result.is_outdated_signal,
                scan_method=result.scan_method,
                scan_error=result.error,
                scanned_at=result.scanned_at,
            )
            db.add(profile)

        logger.info(
            "tech_stack_persisted",
            lead_id=lead_id,
            cms=result.cms,
            frontend=result.frontend_framework,
            outdated=result.is_outdated_signal,
            method=result.scan_method,
            error=result.error,
        )

        return {
            "lead_id": lead_id,
            "cms": result.cms,
            "frontend_framework": result.frontend_framework,
            "hosting_provider": result.hosting_provider,
            "is_outdated_signal": result.is_outdated_signal,
            "detected_count": len(result.detected_technologies),
            "method": result.scan_method,
            "error": result.error,
        }

    try:
        return asyncio.run(_run())
    except Exception as exc:
        logger.error(f"detect_tech_stack_task failed: {exc}", lead_id=lead_id)
        raise self.retry(exc=exc)


@shared_task(
    bind=True,
    name="app.workers.tasks.enrichment_tasks.scan_unscanned_leads_task",
    queue="enrichment",
    max_retries=1,
    soft_time_limit=3600,
    time_limit=3700,
)
def scan_unscanned_leads_task(self) -> dict:
    """
    Batch task: enqueue tech-stack detection for all leads that have never
    been scanned (no TechStackProfile row yet) and have a website URL.

    Runs daily from the beat schedule, staggered after scraping so new leads
    from today's run are picked up immediately.  Each lead is dispatched as
    an individual detect_tech_stack_task so failures are isolated.
    """
    async def _run() -> dict:
        from sqlalchemy import select, outerjoin
        from app.db.models import Lead, TechStackProfile
        from app.db.session import get_db_context

        async with get_db_context() as db:
            # Leads with no TechStackProfile row at all
            result = await db.execute(
                select(Lead.id, Lead.website_url)
                .outerjoin(TechStackProfile, TechStackProfile.lead_id == Lead.id)
                .where(
                    TechStackProfile.lead_id.is_(None),
                    Lead.website_url.isnot(None),
                    Lead.suppressed == False,
                )
                .limit(500)   # cap per-run to avoid queue flooding
            )
            rows = result.fetchall()

        dispatched = 0
        for row in rows:
            detect_tech_stack_task.apply_async(
                args=[str(row[0])],
                countdown=dispatched * 2,   # 2s stagger between tasks
            )
            dispatched += 1

        logger.info("scan_unscanned_leads_task_complete", dispatched=dispatched)
        return {"dispatched": dispatched}

    try:
        return asyncio.run(_run())
    except Exception as exc:
        logger.error(f"scan_unscanned_leads_task failed: {exc}")
        raise self.retry(exc=exc)

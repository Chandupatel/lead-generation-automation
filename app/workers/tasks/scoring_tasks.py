"""
app/workers/tasks/scoring_tasks.py
Celery tasks for lead quality scoring — req §3.5.

Pipeline position (req §5.6):
  Scrape → Dedup/MX validate → [Tech Stack Detection, Phase 3] → Lead Scoring
  → (score >= threshold) → email pipeline
  → (score < threshold)  → status = needs_review
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Optional

from celery import shared_task
from celery.utils.log import get_task_logger

from app.core.config import settings
from app.db.session import get_db_context

logger = get_task_logger(__name__)


@shared_task(
    bind=True,
    name="app.workers.tasks.scoring_tasks.score_new_leads_task",
    queue="enrichment",
    max_retries=2,
    default_retry_delay=120,
    soft_time_limit=1800,
    time_limit=2000,
)
def score_new_leads_task(self) -> dict:
    """
    Score all unscored, unsuppressed leads with a valid email.

    Runs after scraping completes (chained from scraping_tasks via the beat
    schedule and the post-scrape signal in scraping_tasks.sync_leads_to_sheets_task).

    Leads above LEAD_QUALITY_MIN_SCORE stay in CampaignStatusEnum.NEW (eligible
    for the email pipeline).  Leads below it are moved to ``needs_review``.
    """
    async def _run() -> dict:
        from sqlalchemy import select
        from app.db.models import CampaignStatusEnum, Lead, OutreachCampaign
        from app.modules.scoring.lead_scorer import LeadScorer

        scorer = LeadScorer()
        processed = scored_high = scored_low = errors = 0

        async with get_db_context() as db:
            # Fetch all leads that have never been scored and have a campaign
            # still in NEW status — meaning they passed dedup/MX but haven't
            # been evaluated for quality yet.
            result = await db.execute(
                select(Lead)
                .join(OutreachCampaign, OutreachCampaign.lead_id == Lead.id)
                .where(
                    Lead.suppressed == False,
                    Lead.primary_email.isnot(None),
                    Lead.quality_score.is_(None),          # type: ignore[attr-defined]
                    OutreachCampaign.status == CampaignStatusEnum.NEW,
                )
            )
            leads = list(result.scalars().all())

        logger.info(f"score_new_leads_task: {len(leads)} unscored leads found")

        for lead in leads:
            try:
                async with get_db_context() as db:
                    # Re-fetch inside transaction
                    lead_obj = await db.get(Lead, lead.id)
                    if not lead_obj:
                        continue

                    result = await scorer.score(lead_obj)

                    # Persist score (req §3.4 fields)
                    lead_obj.quality_score = result.score               # type: ignore[attr-defined]
                    lead_obj.quality_score_breakdown = result.breakdown_dict  # type: ignore[attr-defined]
                    lead_obj.quality_tier = result.tier                 # type: ignore[attr-defined]
                    lead_obj.scored_at = result.scored_at               # type: ignore[attr-defined]

                    # Gate into pipeline or human review
                    campaign = await db.scalar(
                        select(OutreachCampaign)
                        .where(
                            OutreachCampaign.lead_id == lead.id,
                            OutreachCampaign.status == CampaignStatusEnum.NEW,
                        )
                    )
                    if campaign:
                        if result.score >= settings.LEAD_QUALITY_MIN_SCORE:
                            # Leave as NEW — email pipeline picks it up naturally
                            scored_high += 1
                        else:
                            campaign.status = CampaignStatusEnum.NEEDS_REVIEW
                            scored_low += 1

                processed += 1

            except Exception as e:
                logger.error(
                    "lead_scoring_failed",
                    lead_id=str(lead.id),
                    company=getattr(lead, "company_name", "?"),
                    error=str(e),
                )
                errors += 1
                continue

        logger.info(
            "score_new_leads_task_complete",
            processed=processed,
            above_threshold=scored_high,
            needs_review=scored_low,
            errors=errors,
        )
        return {
            "processed": processed,
            "above_threshold": scored_high,
            "needs_review": scored_low,
            "errors": errors,
        }

    try:
        return asyncio.run(_run())
    except Exception as exc:
        logger.error(f"score_new_leads_task failed: {exc}")
        raise self.retry(exc=exc)


@shared_task(
    bind=True,
    name="app.workers.tasks.scoring_tasks.rescore_lead_task",
    queue="enrichment",
    max_retries=2,
    default_retry_delay=60,
    soft_time_limit=120,
)
def rescore_lead_task(self, lead_id: str) -> dict:
    """
    Re-score a single lead on demand (req §3.6 POST /leads/{id}/rescore).

    After rescoring: if the lead now meets the threshold and its campaign is
    in needs_review, it is promoted back to NEW so the email pipeline sees it.
    """
    async def _run() -> dict:
        from sqlalchemy import select
        from app.db.models import CampaignStatusEnum, Lead, OutreachCampaign
        from app.modules.scoring.lead_scorer import LeadScorer

        lead_uuid = uuid.UUID(lead_id)

        async with get_db_context() as db:
            lead = await db.get(Lead, lead_uuid)
            if not lead:
                return {"error": "lead_not_found"}

            scorer = LeadScorer()
            result = await scorer.score(lead)

            lead.quality_score = result.score                           # type: ignore[attr-defined]
            lead.quality_score_breakdown = result.breakdown_dict        # type: ignore[attr-defined]
            lead.quality_tier = result.tier                             # type: ignore[attr-defined]
            lead.scored_at = result.scored_at                           # type: ignore[attr-defined]

            # Promote / demote campaign status accordingly
            campaign = await db.scalar(
                select(OutreachCampaign)
                .where(OutreachCampaign.lead_id == lead_uuid)
                .where(
                    OutreachCampaign.status.in_([
                        CampaignStatusEnum.NEEDS_REVIEW.value,
                        CampaignStatusEnum.NEW.value,
                    ])
                )
                # BUG-008 fix: always order to get the most recent campaign
                .order_by(OutreachCampaign.created_at.desc())
                .limit(1)
            )
            if campaign:
                if result.score >= settings.LEAD_QUALITY_MIN_SCORE:
                    campaign.status = CampaignStatusEnum.NEW
                else:
                    campaign.status = CampaignStatusEnum.NEEDS_REVIEW

        return {
            "lead_id": lead_id,
            "score": result.score,
            "tier": result.tier,
            "campaign_status": campaign.status if campaign else None,
        }

    try:
        return asyncio.run(_run())
    except Exception as exc:
        raise self.retry(exc=exc)

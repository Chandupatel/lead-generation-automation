"""
app/workers/tasks/research_tasks.py
Celery task for the case-study research workflow — Phase 5.

This task is intentionally NOT on the beat schedule.  Case-study pages are
updated infrequently (monthly at best), and the results require human review
before any lead enters the email pipeline.  It is triggered on demand via
the API endpoint POST /api/v1/admin/research/case-study.
"""
from __future__ import annotations

import asyncio
from typing import List, Optional

from celery import shared_task
from celery.utils.log import get_task_logger

logger = get_task_logger(__name__)


@shared_task(
    bind=True,
    name="app.workers.tasks.research_tasks.run_case_study_research_task",
    queue="enrichment",
    max_retries=1,
    default_retry_delay=300,
    soft_time_limit=600,
    time_limit=700,
)
def run_case_study_research_task(
    self,
    platforms: Optional[List[str]] = None,
    country: str = "USA",
) -> dict:
    """
    Fetch case-study pages for the given platforms, extract client company
    names, and persist them as warm leads in NEEDS_REVIEW status.

    Results are never auto-enrolled in the email pipeline — a human must
    promote each lead to CampaignStatusEnum.NEW before outreach begins.

    ``platforms`` defaults to all three (toptal, arc_dev, gun_io) if None.
    ``country`` is stored on the lead record and used for GDPR routing;
    defaults to USA since most Toptal/Arc.dev case study clients are US-based.
    """
    async def _run() -> dict:
        from app.db.session import get_db_context
        from app.modules.research.case_study_researcher import CaseStudyResearcher

        researcher = CaseStudyResearcher()
        leads = await researcher.research(platforms=platforms, country=country)

        if not leads:
            logger.info("case_study_research_no_leads_extracted")
            return {
                "extracted": 0,
                "saved": 0,
                "skipped_duplicate": 0,
                "platforms": platforms,
            }

        async with get_db_context() as db:
            saved, skipped = await researcher.save_leads(db, leads)

        logger.info(
            "case_study_research_task_complete",
            extracted=len(leads),
            saved=saved,
            skipped_duplicate=skipped,
            platforms=platforms,
        )
        return {
            "extracted": len(leads),
            "saved": saved,
            "skipped_duplicate": skipped,
            "platforms": platforms or ["toptal", "arc_dev", "gun_io"],
        }

    try:
        return asyncio.run(_run())
    except Exception as exc:
        logger.error(f"run_case_study_research_task failed: {exc}")
        raise self.retry(exc=exc)

"""
app/workers/tasks/scraping_tasks.py
Celery tasks for lead scraping and persistence.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

from celery import shared_task
from celery.utils.log import get_task_logger

from app.core.config import settings
from app.core.metrics import scraper_runs_total
from app.db.models import ScraperRun
from app.db.session import get_db_context
from app.modules.scraper.email_extractor import extract_emails_from_website
from app.modules.scraper.lead_service import upsert_lead

logger = get_task_logger(__name__)


def _get_scraper(platform: str):
    """Factory: return the right scraper class for the platform."""
    if platform == "yelp":
        from app.modules.scraper.yelp import YelpScraper
        return YelpScraper()
    elif platform == "clutch":
        from app.modules.scraper.clutch import ClutchScraper
        return ClutchScraper()
    elif platform == "yellowpages":
        from app.modules.scraper.yellowpages import YellowPagesScraper
        return YellowPagesScraper()
    elif platform == "goodfirms":
        from app.modules.scraper.goodfirms import GoodFirmsScraper
        return GoodFirmsScraper()
    elif platform == "topdevelopers":
        from app.modules.scraper.topdevelopers import TopDevelopersScraper
        return TopDevelopersScraper()
    elif platform == "designrush":
        from app.modules.scraper.designrush import DesignRushScraper
        return DesignRushScraper()
    elif platform == "sortlist":
        from app.modules.scraper.sortlist import SortlistScraper
        return SortlistScraper()
    else:
        raise ValueError(f"Unknown platform: {platform}")


@shared_task(
    bind=True,
    name="app.workers.tasks.scraping_tasks.run_scraper_task",
    queue="scraping",
    max_retries=2,
    default_retry_delay=300,
    soft_time_limit=3600,
    time_limit=4000,
)
def run_scraper_task(self, platform: str, country: str = "USA") -> dict:
    """
    Main scraper task. Runs the specified platform scraper and persists leads.
    """
    logger.info(f"Starting scraper: {platform} / {country}")

    async def _run():
        scraper = _get_scraper(platform)
        run_record = None

        async with get_db_context() as db:
            run_record = ScraperRun(
                platform=platform,
                started_at=datetime.now(tz=timezone.utc),
                status="running",
            )
            db.add(run_record)
            await db.flush()
            run_id = run_record.id

        new_count = 0
        dup_count = 0
        email_count = 0
        error_msg = None

        try:
            leads = await scraper.scrape(
                max_leads=settings.SCRAPER_MAX_PER_PLATFORM,
                country=country,
            )

            async with get_db_context() as db:
                for scraped in leads:
                    try:
                        # Extract emails if not already done
                        email_result = await extract_emails_from_website(
                            scraped.website_url, scraped.company_name
                        )

                        lead, is_new = await upsert_lead(db, scraped, email_result)

                        if is_new:
                            new_count += 1
                            if lead and lead.primary_email:
                                email_count += 1
                        else:
                            dup_count += 1

                    except Exception as e:
                        logger.warning(f"Lead upsert failed: {e}")
                        continue

        except Exception as e:
            error_msg = str(e)
            logger.error(f"Scraper error: {e}")
            scraper_runs_total.labels(platform=platform, status="failed").inc()
            raise

        finally:
            async with get_db_context() as db:
                run = await db.get(ScraperRun, run_id)
                if run:
                    run.finished_at = datetime.now(tz=timezone.utc)
                    run.status = "failed" if error_msg else "completed"
                    run.leads_found = new_count + dup_count
                    run.leads_new = new_count
                    run.leads_duplicate = dup_count
                    run.emails_found = email_count
                    run.error_message = error_msg

        # Trigger pipeline: tech-stack detection → scoring → sheets sync (req §5.6)
        from app.workers.tasks.enrichment_tasks import scan_unscanned_leads_task
        from app.workers.tasks.scoring_tasks import score_new_leads_task
        scan_unscanned_leads_task.apply_async(
            link=score_new_leads_task.signature().set(
                link=sync_leads_to_sheets_task.signature()
            )
        )

        return {
            "platform": platform,
            "country": country,
            "leads_new": new_count,
            "leads_duplicate": dup_count,
            "emails_found": email_count,
        }

    try:
        return asyncio.run(_run())
    except Exception as exc:
        logger.error(f"Scraper task failed: {exc}")
        raise self.retry(exc=exc)


@shared_task(
    name="app.workers.tasks.scraping_tasks.sync_leads_to_sheets_task",
    queue="sheets_sync",
)
def sync_leads_to_sheets_task() -> None:
    """Trigger Google Sheets all_leads tab sync after new leads are scraped."""
    from app.workers.tasks.sync_tasks import sync_tab_task
    sync_tab_task.delay("all_leads")

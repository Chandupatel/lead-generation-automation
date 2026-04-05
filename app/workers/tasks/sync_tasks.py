"""
app/workers/tasks/sync_tasks.py
Celery tasks for Google Sheets sync, daily summary, and DLQ reporting.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

from celery import shared_task
from celery.utils.log import get_task_logger
from sqlalchemy import func, select

from app.db.models import (
    DLQItem,
    EmailReply,
    EmailSent,
    Lead,
    Meeting,
    OutreachCampaign,
    ScraperRun,
)
from app.db.session import get_db_context
from app.modules.sheets.sync import SheetsSync
from app.modules.email_agent.notifications import send_daily_summary, send_slack_alert
from app.core.config import settings

logger = get_task_logger(__name__)


@shared_task(
    bind=True,
    name="app.workers.tasks.sync_tasks.full_sheets_sync_task",
    queue="sheets_sync",
    max_retries=2,
    default_retry_delay=300,
    soft_time_limit=1800,
)
def full_sheets_sync_task(self) -> dict:
    """Full nightly Google Sheets resync — all tabs."""
    async def _run():
        syncer = SheetsSync()
        async with get_db_context() as db:
            await syncer.full_sync(db)
        return {"status": "complete"}

    try:
        return asyncio.run(_run())
    except Exception as exc:
        raise self.retry(exc=exc)


@shared_task(
    name="app.workers.tasks.sync_tasks.sync_tab_task",
    queue="sheets_sync",
    max_retries=3,
    default_retry_delay=60,
)
def sync_tab_task(tab_key: str) -> dict:
    """Sync a single Google Sheets tab."""
    async def _run():
        syncer = SheetsSync()
        async with get_db_context() as db:
            await syncer.sync_tab(db, tab_key)
        return {"tab": tab_key, "status": "synced"}

    return asyncio.run(_run())


@shared_task(
    name="app.workers.tasks.sync_tasks.sync_campaign_stats_task",
    queue="sheets_sync",
    soft_time_limit=600,
)
def sync_campaign_stats_task() -> dict:
    """Hourly campaign stats sync to Google Sheets."""
    return sync_tab_task("campaign_stats")


@shared_task(
    name="app.workers.tasks.sync_tasks.send_daily_summary_task",
    queue="sheets_sync",
)
def send_daily_summary_task() -> dict:
    """Compile and send daily summary to Slack."""
    async def _run():
        today_start = datetime.now(tz=timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )

        async with get_db_context() as db:
            sent = await db.scalar(
                select(func.count(EmailSent.id)).where(
                    EmailSent.sent_at >= today_start
                )
            ) or 0

            opens = await db.scalar(
                select(func.count(EmailSent.id)).where(
                    EmailSent.sent_at >= today_start,
                    EmailSent.open_count > 0,
                )
            ) or 0

            replies = await db.scalar(
                select(func.count(EmailReply.id)).where(
                    EmailReply.received_at >= today_start
                )
            ) or 0

            interested = await db.scalar(
                select(func.count(EmailReply.id)).where(
                    EmailReply.received_at >= today_start,
                    EmailReply.ai_classification == "interested",
                )
            ) or 0

            meetings = await db.scalar(
                select(func.count(Meeting.id)).where(
                    Meeting.created_at >= today_start
                )
            ) or 0

            new_leads = await db.scalar(
                select(func.count(Lead.id)).where(
                    Lead.created_at >= today_start
                )
            ) or 0

        stats = {
            "sent": sent,
            "opens": opens,
            "replies": replies,
            "interested": interested,
            "meetings": meetings,
            "new_leads": new_leads,
        }

        await send_daily_summary(stats)
        return stats

    return asyncio.run(_run())


@shared_task(
    name="app.workers.tasks.sync_tasks.dlq_report_task",
    queue="sheets_sync",
)
def dlq_report_task() -> dict:
    """Daily DLQ report — alert if unresolved items exist."""
    async def _run():
        async with get_db_context() as db:
            count = await db.scalar(
                select(func.count(DLQItem.id)).where(
                    DLQItem.replayed == False,
                    DLQItem.expires_at > datetime.now(tz=timezone.utc),
                )
            ) or 0

        if count > 0:
            await send_slack_alert(
                channel=settings.SLACK_OPS_CHANNEL,
                message=f"🗑 DLQ Report: {count} unresolved failed task(s) pending review. Use POST /api/v1/admin/dlq/replay to retry.",
                severity="medium",
            )

        return {"dlq_items": count}

    return asyncio.run(_run())


@shared_task(
    name="app.workers.tasks.sync_tasks.push_to_dlq_task",
    queue="dlq",
)
def push_to_dlq_task(
    task_name: str,
    task_id: str,
    payload: dict,
    error_message: str,
    retry_count: int = 0,
) -> None:
    """Record a failed task in the DLQ for manual replay."""
    async def _run():
        async with get_db_context() as db:
            item = DLQItem(
                task_name=task_name,
                task_id=task_id,
                payload=json.dumps(payload),
                error_message=error_message,
                retry_count=retry_count,
                expires_at=datetime.now(tz=timezone.utc) + timedelta(days=7),
            )
            db.add(item)

    asyncio.run(_run())
    logger.warning("task_pushed_to_dlq", task=task_name, task_id=task_id)

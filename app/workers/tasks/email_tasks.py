"""
app/workers/tasks/email_tasks.py
Celery tasks for sending initial outreach emails.
Enforces daily limits and per-domain deduplication.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Optional
from celery import shared_task
from celery.utils.log import get_task_logger
from sqlalchemy import select, update

from app.core.config import settings
from app.db.models import (
    CampaignStatusEnum,
    EmailSent,
    EmailTypeEnum,
    Lead,
    OutreachCampaign,
)
from app.db.session import get_db_context
from app.modules.ai_engine.personalization import generate_cold_email
from app.modules.email_agent.sender import EmailSender
from app.modules.followup.evaluator import get_campaigns_needing_initial_email

logger = get_task_logger(__name__)


def _get_redis():
    import redis.asyncio as aioredis
    return aioredis.from_url(settings.REDIS_URL)


def _get_sender():
    import redis.asyncio as aioredis
    r = aioredis.from_url(settings.REDIS_URL)
    return EmailSender(r)


@shared_task(
    bind=True,
    name="app.workers.tasks.email_tasks.process_initial_emails_task",
    queue="email_send",
    max_retries=0,  # Do not auto-retry the batch processor
    soft_time_limit=7200,
)
def process_initial_emails_task(self) -> dict:
    """
    Process up to EMAIL_DAILY_LIMIT initial outreach emails.
    Each email is sent as a separate sub-task for isolation.
    """
    async def _run():
        sender = _get_sender()
        try:
            current = await sender.get_daily_sent_count()
            remaining = settings.EMAIL_DAILY_LIMIT - current

            if remaining <= 0:
                logger.info("daily_email_limit_reached", limit=settings.EMAIL_DAILY_LIMIT)
                return {"sent": 0, "skipped": "daily_limit_reached"}

            async with get_db_context() as db:
                campaigns = await get_campaigns_needing_initial_email(db, limit=remaining)

            logger.info(f"Processing {len(campaigns)} initial emails")
            dispatched = 0

            for campaign in campaigns:
                send_initial_email_task.apply_async(
                    args=[str(campaign.id)],
                    countdown=dispatched * 5,  # Stagger task submission
                )
                dispatched += 1

            return {"dispatched": dispatched}
        finally:
            # BUG-010 fix: always close Redis regardless of exception path
            await sender._redis.aclose()

    return asyncio.run(_run())


@shared_task(
    bind=True,
    name="app.workers.tasks.email_tasks.send_initial_email_task",
    queue="email_send",
    max_retries=3,
    default_retry_delay=300,
    soft_time_limit=600,
)
def send_initial_email_task(self, campaign_id: str) -> dict:
    """
    Send the initial cold email for a single campaign.
    Handles personalization, sending, and DB recording.
    """
    async def _run():
        campaign_uuid = uuid.UUID(campaign_id)

        async with get_db_context() as db:
            campaign = await db.get(OutreachCampaign, campaign_uuid)
            if not campaign:
                return {"error": "campaign_not_found"}

            lead = await db.get(Lead, campaign.lead_id)
            if not lead or not lead.primary_email:
                return {"error": "no_email"}

            # Re-check suppression
            from app.modules.email_agent.deliverability import is_email_suppressed
            if await is_email_suppressed(db, lead.primary_email):
                campaign.status = CampaignStatusEnum.UNSUBSCRIBED
                return {"error": "suppressed"}

            # Re-check daily limit
            sender = _get_sender()
            if not await sender.can_send_today():
                logger.info("Daily limit reached during task execution")
                await sender._redis.aclose()
                return {"skipped": "daily_limit"}

            # Build tech stack summary for email personalisation (req §4.7)
            tech_stack_summary: Optional[str] = None
            try:
                from sqlalchemy import select as _select
                from app.db.models import TechStackProfile
                profile = await db.scalar(
                    _select(TechStackProfile).where(TechStackProfile.lead_id == lead.id)
                )
                if profile and not profile.scan_error:
                    from app.modules.enrichment.tech_stack import TechStackResult
                    ts = TechStackResult(
                        cms=profile.cms,
                        frontend_framework=profile.frontend_framework,
                        hosting_provider=profile.hosting_provider,
                        ecommerce_platform=profile.ecommerce_platform,
                        analytics_tools=profile.analytics_tools or [],
                        detected_technologies=profile.detected_technologies or [],
                        is_outdated_signal=profile.is_outdated_signal,
                    )
                    tech_stack_summary = ts.human_summary() or None
            except Exception as _ts_err:
                logger.warning(f"tech_stack_summary_fetch_failed: {_ts_err}")
                # Graceful fallback — send generic email (req §4.7)

            # Generate personalized email
            personalized = await generate_cold_email(
                company_name=lead.company_name,
                website_url=lead.website_url,
                services_scraped=lead.services_offered,
                country=lead.country,
                employee_count=lead.employee_count_raw,
                founded_year=lead.founded_year,
                tech_stack_summary=tech_stack_summary,
            )

            try:
                # BUG-004 fix: GDPR flag passed to sender so it handles
                # unsubscribe URL substitution correctly there (not here).
                from app.modules.email_agent.deliverability import is_gdpr_country
                is_eu = is_gdpr_country(str(lead.country))

                message_id = await sender.send_email(
                    to_email=lead.primary_email,
                    subject=personalized.selected_subject,
                    body=personalized.body,
                    lead_id=str(lead.id),
                    campaign_id=campaign_id,
                    email_type="initial",
                    is_gdpr_country=is_eu,
                )

                # Record the sent email
                body_hash = sender.compute_body_hash(personalized.body)
                email_sent = EmailSent(
                    campaign_id=campaign_uuid,
                    lead_id=lead.id,
                    email_type=EmailTypeEnum.INITIAL,
                    subject=personalized.selected_subject,
                    body_hash=body_hash,
                    message_id=message_id,
                    sent_at=datetime.now(tz=timezone.utc),
                    subject_variant=personalized.subject_variant,
                )
                db.add(email_sent)

                # Update campaign
                campaign.status = CampaignStatusEnum.AWAITING_REPLY
                campaign.current_step = 1
                campaign.last_contacted_at = datetime.now(tz=timezone.utc)
                campaign.updated_at = datetime.now(tz=timezone.utc)

                await sender._redis.aclose()

                return {
                    "sent": True,
                    "to": lead.primary_email,
                    "company": lead.company_name,
                    "message_id": message_id,
                }

            except RuntimeError as e:
                if "daily limit" in str(e).lower():
                    await sender._redis.aclose()
                    return {"skipped": "daily_limit"}
                raise

    try:
        return asyncio.run(_run())
    except Exception as exc:
        logger.error(f"send_initial_email_task failed: {exc}")
        raise self.retry(exc=exc)


@shared_task(
    bind=True,
    name="app.workers.tasks.email_tasks.send_reply_email_task",
    queue="email_send",
    max_retries=3,
    default_retry_delay=120,
)
def send_reply_email_task(
    self,
    campaign_id: str,
    lead_id: str,
    subject: str,
    body: str,
    in_reply_to: str = None,
    email_type: str = "response",
) -> dict:
    """Send an AI-generated reply to an inbound email."""
    async def _run():
        campaign_uuid = uuid.UUID(campaign_id)
        lead_uuid = uuid.UUID(lead_id)

        async with get_db_context() as db:
            lead = await db.get(Lead, lead_uuid)
            if not lead or not lead.primary_email:
                return {"error": "no_lead"}

            sender = _get_sender()
            try:
                message_id = await sender.send_email(
                    to_email=lead.primary_email,
                    subject=subject,
                    body=body,
                    lead_id=lead_id,
                    campaign_id=campaign_id,
                    email_type=email_type,
                    in_reply_to=in_reply_to,
                )

                email_sent = EmailSent(
                    campaign_id=campaign_uuid,
                    lead_id=lead_uuid,
                    email_type=EmailTypeEnum.RESPONSE,
                    subject=subject,
                    body_hash=sender.compute_body_hash(body),
                    message_id=message_id,
                    sent_at=datetime.now(tz=timezone.utc),
                )
                db.add(email_sent)
                return {"sent": True, "message_id": message_id}
            finally:
                await sender._redis.aclose()

    try:
        return asyncio.run(_run())
    except Exception as exc:
        raise self.retry(exc=exc)

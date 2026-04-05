"""
app/workers/tasks/followup_tasks.py
Celery tasks for daily follow-up sequence evaluation and sending.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

from celery import shared_task
from celery.utils.log import get_task_logger
from sqlalchemy.orm import selectinload

from app.db.models import EmailSent, EmailTypeEnum, Lead, OutreachCampaign
from app.db.session import get_db_context
from app.modules.ai_engine.personalization import generate_followup_email
from app.modules.email_agent.sender import EmailSender
from app.modules.followup.evaluator import FollowupEvaluator

logger = get_task_logger(__name__)

STEP_TO_EMAIL_TYPE = {
    2: EmailTypeEnum.FOLLOWUP_1,
    3: EmailTypeEnum.FOLLOWUP_2,
    4: EmailTypeEnum.FOLLOWUP_3,
}

STEP_TO_FOLLOWUP_NUM = {2: 1, 3: 2, 4: 3}


@shared_task(
    bind=True,
    name="app.workers.tasks.followup_tasks.evaluate_followups_task",
    queue="followup",
    max_retries=1,
    soft_time_limit=3600,
)
def evaluate_followups_task(self) -> dict:
    """
    Daily evaluation: checks all active campaigns and dispatches follow-up
    send tasks for any that are overdue.
    """
    async def _run():
        async with get_db_context() as db:
            evaluator = FollowupEvaluator(db)
            due_campaigns = await evaluator.get_campaigns_due_for_followup()

        logger.info(f"Follow-up evaluation: {len(due_campaigns)} campaigns due")
        dispatched = 0
        marked_cold = 0

        for campaign, step in due_campaigns:
            if step == -1:
                # Mark as cold
                mark_campaign_cold_task.apply_async(args=[str(campaign.id)])
                marked_cold += 1
            else:
                # Send follow-up
                send_followup_email_task.apply_async(
                    args=[str(campaign.id), step],
                    countdown=dispatched * 10,
                )
                dispatched += 1

        return {
            "evaluated": len(due_campaigns),
            "dispatched": dispatched,
            "marked_cold": marked_cold,
        }

    try:
        return asyncio.run(_run())
    except Exception as exc:
        raise self.retry(exc=exc)


@shared_task(
    bind=True,
    name="app.workers.tasks.followup_tasks.send_followup_email_task",
    queue="followup",
    max_retries=3,
    default_retry_delay=300,
    soft_time_limit=600,
)
def send_followup_email_task(self, campaign_id: str, step: int) -> dict:
    """
    Send a single follow-up email for a campaign at the given step.
    """
    async def _run():
        campaign_uuid = uuid.UUID(campaign_id)

        async with get_db_context() as db:
            from sqlalchemy import select
            result = await db.execute(
                select(OutreachCampaign)
                .options(selectinload(OutreachCampaign.lead))
                .where(OutreachCampaign.id == campaign_uuid)
            )
            campaign = result.scalar_one_or_none()
            if not campaign:
                return {"error": "campaign_not_found"}

            lead = campaign.lead
            if not lead or not lead.primary_email:
                return {"error": "no_email"}

            # Check lead not suppressed
            from app.modules.email_agent.deliverability import is_email_suppressed
            if await is_email_suppressed(db, lead.primary_email) or lead.suppressed:
                return {"skipped": "suppressed"}

            followup_num = STEP_TO_FOLLOWUP_NUM.get(step, 1)

            # Generate personalized follow-up
            personalized = await generate_followup_email(
                company_name=lead.company_name,
                country=lead.country,
                services_scraped=lead.services_offered,
                followup_step=followup_num,
            )

            # Find in_reply_to from original email
            from sqlalchemy import select as sa_select
            orig_result = await db.execute(
                sa_select(EmailSent)
                .where(
                    EmailSent.campaign_id == campaign_uuid,
                    EmailSent.email_type == EmailTypeEnum.INITIAL,
                )
                .limit(1)
            )
            original = orig_result.scalar_one_or_none()
            in_reply_to = original.message_id if original else None

            import redis.asyncio as aioredis
            from app.core.config import settings as cfg
            r = aioredis.from_url(cfg.REDIS_URL)
            sender = EmailSender(r)

            try:
                if not await sender.can_send_today():
                    return {"skipped": "daily_limit"}

                message_id = await sender.send_email(
                    to_email=lead.primary_email,
                    subject=personalized.selected_subject,
                    body=personalized.body,
                    lead_id=str(lead.id),
                    campaign_id=campaign_id,
                    email_type=f"followup_{followup_num}",
                    in_reply_to=in_reply_to,
                )

                email_type = STEP_TO_EMAIL_TYPE.get(step, EmailTypeEnum.FOLLOWUP_1)
                email_sent = EmailSent(
                    campaign_id=campaign_uuid,
                    lead_id=lead.id,
                    email_type=email_type,
                    subject=personalized.selected_subject,
                    body_hash=sender.compute_body_hash(personalized.body),
                    message_id=message_id,
                    sent_at=datetime.now(tz=timezone.utc),
                    subject_variant=personalized.subject_variant,
                )
                db.add(email_sent)

                # Advance campaign step
                evaluator = FollowupEvaluator(db)
                await evaluator.advance_campaign_step(campaign_uuid, step)

                return {
                    "sent": True,
                    "step": step,
                    "to": lead.primary_email,
                    "company": lead.company_name,
                }
            finally:
                await r.aclose()

    try:
        return asyncio.run(_run())
    except Exception as exc:
        logger.error(f"send_followup_task failed: {exc}")
        raise self.retry(exc=exc)


@shared_task(
    name="app.workers.tasks.followup_tasks.mark_campaign_cold_task",
    queue="followup",
)
def mark_campaign_cold_task(campaign_id: str) -> None:
    async def _run():
        async with get_db_context() as db:
            evaluator = FollowupEvaluator(db)
            await evaluator.mark_campaign_cold(uuid.UUID(campaign_id))

    asyncio.run(_run())

"""
app/workers/tasks/ai_tasks.py
Celery tasks for inbox polling, reply classification, and automated response.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Optional

from celery import shared_task
from celery.utils.log import get_task_logger
from sqlalchemy import select, update
from sqlalchemy.orm import selectinload

from app.db.models import (
    CampaignStatusEnum,
    EmailReply,
    Lead,
    OutreachCampaign,
    ReplyClassificationEnum,
    SuppressionReasonEnum,
)
from app.db.session import get_db_context
from app.modules.ai_engine.classifier import classify_reply
from app.modules.ai_engine.responder import generate_reply
from app.modules.email_agent.deliverability import handle_unsubscribe
from app.modules.email_agent.notifications import (
    send_human_escalation_alert,
    send_meeting_briefing,
)
from app.modules.email_agent.receiver import GmailReceiver, InboundEmail
from app.modules.scheduler.calendly import CalendlyClient

logger = get_task_logger(__name__)


@shared_task(
    bind=True,
    name="app.workers.tasks.ai_tasks.poll_inbox_task",
    queue="ai_classify",
    max_retries=2,
    default_retry_delay=60,
    soft_time_limit=300,
)
def poll_inbox_task(self) -> dict:
    """
    Poll Gmail inbox for new replies every 10 minutes.
    Dispatches classification tasks for each new reply found.
    """
    async def _run():
        receiver = GmailReceiver()
        try:
            inbound_emails = await receiver.fetch_new_replies()
        except Exception as e:
            logger.error(f"Inbox poll failed: {e}")
            raise

        dispatched = 0
        for inbound in inbound_emails:
            classify_and_respond_task.apply_async(
                kwargs={
                    "from_email": inbound.from_email,
                    "from_name": inbound.from_name,
                    "subject": inbound.subject,
                    "body": receiver.extract_reply_body_only(inbound.body_plain),
                    "in_reply_to": inbound.in_reply_to,
                    "thread_id": inbound.thread_id,
                    "is_auto_reply": inbound.is_auto_reply,
                    "received_at": inbound.received_at.isoformat(),
                }
            )
            dispatched += 1

        logger.info(f"Inbox poll: {dispatched} replies dispatched for classification")
        return {"dispatched": dispatched}

    try:
        return asyncio.run(_run())
    except Exception as exc:
        raise self.retry(exc=exc)


@shared_task(
    bind=True,
    name="app.workers.tasks.ai_tasks.classify_and_respond_task",
    queue="ai_classify",
    max_retries=3,
    default_retry_delay=30,
    soft_time_limit=300,
)
def classify_and_respond_task(
    self,
    from_email: str,
    from_name: Optional[str],
    subject: str,
    body: str,
    in_reply_to: Optional[str],
    thread_id: Optional[str],
    is_auto_reply: bool,
    received_at: str,
) -> dict:
    """
    Classify an incoming reply and take the appropriate action.
    """
    async def _run():
        # Find the lead by email
        async with get_db_context() as db:
            result = await db.execute(
                select(Lead).where(Lead.primary_email == from_email.lower())
            )
            lead = result.scalar_one_or_none()

            if not lead:
                logger.warning("reply_no_lead_found", from_email=from_email)
                return {"skipped": "no_lead"}

            # Find active campaign
            camp_result = await db.execute(
                select(OutreachCampaign)
                .where(
                    OutreachCampaign.lead_id == lead.id,
                    OutreachCampaign.status.in_([
                        CampaignStatusEnum.AWAITING_REPLY.value,
                        CampaignStatusEnum.CONTACTED.value,
                    ])
                )
                .order_by(OutreachCampaign.updated_at.desc())
                .limit(1)
            )
            campaign = camp_result.scalar_one_or_none()

            if not campaign:
                logger.warning("reply_no_active_campaign", from_email=from_email)
                return {"skipped": "no_active_campaign"}

            # Handle OOO without AI classification
            if is_auto_reply:
                reply_record = EmailReply(
                    campaign_id=campaign.id,
                    lead_id=lead.id,
                    received_at=datetime.fromisoformat(received_at),
                    raw_body=body,
                    sender_email=from_email,
                    ai_classification=ReplyClassificationEnum.OUT_OF_OFFICE,
                    ai_confidence_score=1.0,
                    ai_rationale="Detected as auto-reply",
                    gmail_thread_id=thread_id,
                    handled_at=datetime.now(tz=timezone.utc),
                    reply_sent=False,
                )
                db.add(reply_record)
                return {"classification": "out_of_office", "action": "ignored"}

            # AI classification
            classification_result = await classify_reply(body)
            cls = classification_result.classification

            # Record reply
            reply_record = EmailReply(
                campaign_id=campaign.id,
                lead_id=lead.id,
                received_at=datetime.fromisoformat(received_at),
                raw_body=body,
                sender_email=from_email,
                ai_classification=cls,
                ai_confidence_score=classification_result.confidence,
                ai_rationale=classification_result.rationale,
                flagged_for_review=classification_result.needs_human_review,
                gmail_thread_id=thread_id,
            )
            db.add(reply_record)
            await db.flush()

            # Human escalation
            if classification_result.needs_human_review or classification_result.is_aggressive_or_legal:
                await send_human_escalation_alert(
                    company_name=lead.company_name,
                    lead_id=str(lead.id),
                    reason=classification_result.rationale,
                    reply_preview=body[:500],
                )
                reply_record.handled_at = datetime.now(tz=timezone.utc)
                return {"classification": cls.value, "action": "escalated_to_human"}

            # Handle unsubscribe immediately
            if cls == ReplyClassificationEnum.UNSUBSCRIBE:
                await handle_unsubscribe(db, from_email, lead.id)
                reply_record.handled_at = datetime.now(tz=timezone.utc)
                return {"classification": "unsubscribe", "action": "suppressed"}

            # Update campaign status
            new_status_map = {
                ReplyClassificationEnum.INTERESTED: CampaignStatusEnum.INTERESTED,
                ReplyClassificationEnum.NOT_INTERESTED: CampaignStatusEnum.NOT_INTERESTED,
                ReplyClassificationEnum.NEED_INFO: CampaignStatusEnum.NEED_INFO,
            }
            new_status = new_status_map.get(cls)
            if new_status:
                campaign.status = new_status
                campaign.updated_at = datetime.now(tz=timezone.utc)

            # Generate and send AI reply
            generated = await generate_reply(
                original_reply_text=body,
                classification=classification_result,
                company_name=lead.company_name,
                services_offered=lead.services_offered,
                first_name=from_name.split()[0] if from_name else None,
                country=lead.country,
            )

            if generated:
                # Add Calendly link for interested/need_info
                reply_body = generated.body
                if generated.include_calendly_link:
                    calendly_client = CalendlyClient()
                    booking_url = calendly_client.get_booking_url(
                        prefill_name=from_name,
                        prefill_email=from_email,
                    )
                    reply_body += f"\n\n📅 Book a 15-minute call: {booking_url}"

                # Queue reply send
                from app.workers.tasks.email_tasks import send_reply_email_task
                send_reply_email_task.apply_async(kwargs={
                    "campaign_id": str(campaign.id),
                    "lead_id": str(lead.id),
                    "subject": generated.subject,
                    "body": reply_body,
                    "in_reply_to": in_reply_to,
                    "email_type": "response",
                })
                reply_record.reply_sent = True

            reply_record.handled_at = datetime.now(tz=timezone.utc)

            # Notify sales if meeting link sent
            if cls == ReplyClassificationEnum.INTERESTED:
                await send_human_escalation_alert(
                    company_name=lead.company_name,
                    lead_id=str(lead.id),
                    reason="Lead classified as INTERESTED — Calendly link sent",
                    reply_preview=body[:300],
                )
                # Sync to sheets
                from app.workers.tasks.sync_tasks import sync_tab_task
                sync_tab_task.delay("interested_leads")

            return {
                "classification": cls.value,
                "confidence": classification_result.confidence,
                "reply_sent": generated is not None,
            }

    try:
        return asyncio.run(_run())
    except Exception as exc:
        logger.error(f"classify_and_respond_task failed: {exc}")
        raise self.retry(exc=exc)

"""
app/modules/email_agent/deliverability.py
Handles bounces, unsubscribes, spam complaints, and suppression list management.
Ensures CAN-SPAM and GDPR compliance at every touchpoint.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.core.metrics import emails_bounced_total, unsubscribes_total
from app.db.models import (
    CampaignStatusEnum,
    EmailSent,
    Lead,
    OutreachCampaign,
    SuppressionList,
    SuppressionReasonEnum,
)
from app.modules.sheets.sync import queue_sheets_sync

logger = get_logger(__name__)


async def handle_hard_bounce(
    db: AsyncSession,
    email_address: str,
    lead_id: Optional[uuid.UUID] = None,
) -> None:
    """
    Hard bounce: permanently invalid email.
    - Add to suppression list
    - Mark all campaigns for this lead as bounced
    - Mark lead as suppressed
    """
    await add_to_suppression_list(
        db, email_address, SuppressionReasonEnum.HARD_BOUNCE
    )

    if lead_id:
        await db.execute(
            update(OutreachCampaign)
            .where(OutreachCampaign.lead_id == lead_id)
            .values(status=CampaignStatusEnum.BOUNCED, updated_at=datetime.now(tz=timezone.utc))
        )
        await db.execute(
            update(EmailSent)
            .where(EmailSent.lead_id == lead_id)
            .values(bounced=True, bounce_type="hard")
        )
        await db.execute(
            update(Lead)
            .where(Lead.id == lead_id)
            .values(
                suppressed=True,
                suppression_reason=SuppressionReasonEnum.HARD_BOUNCE,
                updated_at=datetime.now(tz=timezone.utc),
            )
        )

    emails_bounced_total.labels(bounce_type="hard").inc()
    logger.info("hard_bounce_handled", email=email_address, lead_id=str(lead_id))
    await queue_sheets_sync("unsubscribes")


async def handle_soft_bounce(
    db: AsyncSession,
    email_sent_id: uuid.UUID,
    lead_id: uuid.UUID,
) -> None:
    """
    Soft bounce: temporary delivery failure.
    After 3 soft bounces, treat as hard bounce.
    """
    email_sent = await db.get(EmailSent, email_sent_id)
    if not email_sent:
        return

    new_count = (email_sent.soft_bounce_count or 0) + 1
    email_sent.soft_bounce_count = new_count
    email_sent.bounce_type = "soft"

    emails_bounced_total.labels(bounce_type="soft").inc()

    if new_count >= 3:
        logger.warning("soft_bounce_threshold_reached", lead_id=str(lead_id), count=new_count)
        lead = await db.get(Lead, lead_id)
        if lead and lead.primary_email:
            await handle_hard_bounce(db, lead.primary_email, lead_id)
    else:
        logger.info("soft_bounce_recorded", lead_id=str(lead_id), count=new_count)


async def handle_unsubscribe(
    db: AsyncSession,
    email_address: str,
    lead_id: Optional[uuid.UUID] = None,
) -> None:
    """
    Process unsubscribe request.
    GDPR/CAN-SPAM: must be honored immediately and permanently.
    """
    await add_to_suppression_list(
        db, email_address, SuppressionReasonEnum.UNSUBSCRIBED
    )

    if lead_id:
        await db.execute(
            update(OutreachCampaign)
            .where(OutreachCampaign.lead_id == lead_id)
            .values(
                status=CampaignStatusEnum.UNSUBSCRIBED,
                updated_at=datetime.now(tz=timezone.utc),
            )
        )
        await db.execute(
            update(Lead)
            .where(Lead.id == lead_id)
            .values(
                suppressed=True,
                suppression_reason=SuppressionReasonEnum.UNSUBSCRIBED,
                updated_at=datetime.now(tz=timezone.utc),
            )
        )

    unsubscribes_total.inc()
    logger.info("unsubscribe_handled", email=email_address, lead_id=str(lead_id))
    await queue_sheets_sync("unsubscribes")


async def handle_spam_complaint(
    db: AsyncSession,
    email_address: str,
    lead_id: Optional[uuid.UUID] = None,
) -> None:
    """
    Spam complaint: treat like hard bounce + unsubscribe.
    Also triggers a Slack alert for investigation.
    """
    await add_to_suppression_list(
        db, email_address, SuppressionReasonEnum.SPAM_COMPLAINT
    )
    if lead_id:
        await handle_unsubscribe(db, email_address, lead_id)

    from app.modules.email_agent.notifications import send_slack_alert
    await send_slack_alert(
        channel=settings.SLACK_OPS_CHANNEL,
        message=f"⚠️ Spam complaint received from {email_address}. Lead suppressed.",
        severity="high",
    )
    logger.warning("spam_complaint_handled", email=email_address)


async def add_to_suppression_list(
    db: AsyncSession,
    email_address: str,
    reason: SuppressionReasonEnum,
    notes: Optional[str] = None,
) -> None:
    """Add an email to the permanent suppression list."""
    email_lower = email_address.lower().strip()
    domain = email_lower.split("@")[1] if "@" in email_lower else None

    existing = await db.scalar(
        select(SuppressionList).where(SuppressionList.email == email_lower)
    )
    if existing:
        logger.debug("suppression_already_exists", email=email_lower)
        return

    suppression = SuppressionList(
        email=email_lower,
        domain=domain,
        reason=reason,
        notes=notes,
    )
    db.add(suppression)
    logger.info("suppression_added", email=email_lower, reason=reason.value)


async def is_email_suppressed(db: AsyncSession, email_address: str) -> bool:
    """Check if an email address is on the suppression list."""
    result = await db.scalar(
        select(SuppressionList).where(
            SuppressionList.email == email_address.lower().strip()
        )
    )
    return result is not None


async def track_email_open(db: AsyncSession, campaign_id: uuid.UUID, lead_id: uuid.UUID) -> None:
    """Record an email open event."""
    from app.core.metrics import emails_opened_total

    result = await db.execute(
        select(EmailSent)
        .where(
            EmailSent.campaign_id == campaign_id,
            EmailSent.lead_id == lead_id,
        )
        .order_by(EmailSent.created_at.desc())
        .limit(1)
    )
    email_sent = result.scalar_one_or_none()
    if email_sent:
        email_sent.open_count = (email_sent.open_count or 0) + 1
        emails_opened_total.inc()
        logger.debug("email_open_tracked", campaign_id=str(campaign_id))


# ── GDPR compliance routing (req §5.2 — Phase 4) ─────────────────

# Country codes that require GDPR-compliant email treatment.
# EU + individual EU member states supported by Sortlist scraper.
GDPR_COUNTRY_CODES: frozenset = frozenset({
    "EU", "DE", "FR", "NL", "BE", "ES",
    # EEA countries (GDPR applies):
    "AT", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "GR", "HU",
    "IE", "IT", "LV", "LT", "LU", "MT", "PL", "PT", "RO", "SK",
    "SI", "SE", "IS", "LI", "NO",
})


def is_gdpr_country(country_code: str) -> bool:
    """
    Return True if the country code triggers GDPR email-compliance obligations.

    Used by email sender and template builders to add mandatory disclosures
    (controller identity, lawful basis, unsubscribe mechanism) required by
    GDPR Art. 13/14 when processing EU/EEA lead data (req §5.2).
    """
    return country_code.upper() in GDPR_COUNTRY_CODES


def gdpr_required_footer(company_name: str = "FBIP", unsub_url: str = "") -> str:
    """
    Return the mandatory GDPR disclosure footer for EU outreach emails.

    Must be appended to every email sent to a GDPR-country lead (req §5.2).
    Covers:
      - Controller identity (Art. 13(1)(a))
      - Lawful basis — legitimate interest (Art. 6(1)(f) + Art. 13(1)(d))
      - Right to object / unsubscribe (Art. 21)

    BUG-004 fix: ``unsub_url`` must be the real unsubscribe URL, generated
    by ``generate_unsubscribe_token``. The sender.py builds this before
    calling ``_add_footer_plain`` — callers must pass the URL explicitly.
    The placeholder form is intentionally removed to prevent accidental
    sending of an unsubstituted footer.
    """
    if not unsub_url:
        raise ValueError(
            "gdpr_required_footer requires unsub_url — pass the real unsubscribe URL "
            "generated by generate_unsubscribe_token(). Never call with an empty URL."
        )
    return (
        f"\n\n---\n"
        f"This email was sent by {company_name}. Your business contact details "
        f"were sourced from a public business directory and are processed on the "
        f"lawful basis of legitimate interest (GDPR Art. 6(1)(f)) for B2B "
        f"outreach purposes. You have the right to object to this processing at "
        f"any time. To unsubscribe or request erasure of your data: {unsub_url}"
    )

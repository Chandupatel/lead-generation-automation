"""
app/modules/followup/evaluator.py
Daily evaluation of active campaigns.
Advances leads through follow-up sequence per state machine rules.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.logging import get_logger
from app.db.models import (
    CampaignStatusEnum,
    Lead,
    OutreachCampaign,
)

logger = get_logger(__name__)

# States that mean the campaign is TERMINAL — no more follow-ups
TERMINAL_STATUSES = {
    CampaignStatusEnum.INTERESTED,
    CampaignStatusEnum.NOT_INTERESTED,
    CampaignStatusEnum.MEETING_BOOKED,
    CampaignStatusEnum.UNSUBSCRIBED,
    CampaignStatusEnum.BOUNCED,
    CampaignStatusEnum.COLD,
    CampaignStatusEnum.PAUSED,
    CampaignStatusEnum.NEEDS_REVIEW,  # held for human review; not in email sequence
}

# States eligible for follow-up evaluation
ACTIVE_STATUSES = {
    CampaignStatusEnum.CONTACTED,
    CampaignStatusEnum.AWAITING_REPLY,
}


class FollowupEvaluator:
    """
    Evaluates campaigns daily and determines follow-up actions.
    Returns a list of (campaign, follow_up_step) tuples for processing.
    """

    def __init__(self, db: AsyncSession):
        self.db = db
        # NOTE: do not cache self.now at __init__ — _evaluate_campaign
        # needs the real current time each call, not a frozen value.
        # Use self._now property instead.


    @property
    def _now(self) -> datetime:
        """Always return the real current UTC time (never frozen at init)."""
        return datetime.now(tz=timezone.utc)

    async def get_campaigns_due_for_followup(self) -> List[Tuple[OutreachCampaign, int]]:
        """
        Return all campaigns that are due for a follow-up action today.
        Returns list of (campaign, step_to_send) tuples.
        """
        result = await self.db.execute(
            select(OutreachCampaign)
            .options(selectinload(OutreachCampaign.lead))
            .where(
                OutreachCampaign.status.in_(
                    [s.value for s in ACTIVE_STATUSES]
                ),
                OutreachCampaign.last_contacted_at.isnot(None),
            )
        )
        campaigns = result.scalars().all()

        due: List[Tuple[OutreachCampaign, int]] = []
        for campaign in campaigns:
            action = self._evaluate_campaign(campaign)
            if action is not None:
                due.append((campaign, action))

        logger.info("followup_evaluation_complete", total_active=len(campaigns), due=len(due))
        return due

    def _evaluate_campaign(self, campaign: OutreachCampaign) -> Optional[int]:
        """
        Determine what action to take for a campaign.
        Returns the follow-up step number (2, 3, 4) or None if no action needed.
        Returns -1 to mark as COLD.
        """
        # Skip terminal states
        try:
            status_enum = CampaignStatusEnum(campaign.status)
        except ValueError:
            return None

        if status_enum in TERMINAL_STATUSES:
            return None

        if not campaign.last_contacted_at:
            return None

        last_contact = campaign.last_contacted_at
        if last_contact.tzinfo is None:
            last_contact = last_contact.replace(tzinfo=timezone.utc)

        days_elapsed = (self._now - last_contact).days
        step = campaign.current_step

        # Step 1 (initial) was sent → check for follow-up 1 at Day 4
        if step == 1 and days_elapsed >= settings.FOLLOWUP_1_DAY:
            return 2

        # Follow-up 1 sent → check for follow-up 2 at Day 8
        elif step == 2 and days_elapsed >= settings.FOLLOWUP_2_DAY:
            return 3

        # Follow-up 2 sent → check for follow-up 3 at Day 12
        elif step == 3 and days_elapsed >= settings.FOLLOWUP_3_DAY:
            return 4

        # Follow-up 3 sent → mark cold at Day 13+
        elif step == 4 and days_elapsed >= settings.FOLLOWUP_COLD_DAY:
            return -1  # Mark as COLD

        return None

    async def mark_campaign_cold(self, campaign_id: uuid.UUID) -> None:
        campaign = await self.db.get(OutreachCampaign, campaign_id)
        if campaign:
            campaign.status = CampaignStatusEnum.COLD
            campaign.updated_at = self._now
            logger.info("campaign_marked_cold", campaign_id=str(campaign_id))

    async def advance_campaign_step(
        self,
        campaign_id: uuid.UUID,
        new_step: int,
    ) -> None:
        """Update campaign step and last_contacted_at after sending a follow-up."""
        campaign = await self.db.get(OutreachCampaign, campaign_id)
        if campaign:
            campaign.current_step = new_step
            campaign.last_contacted_at = self._now
            campaign.status = CampaignStatusEnum.AWAITING_REPLY
            campaign.updated_at = self._now


async def get_campaigns_needing_initial_email(
    db: AsyncSession,
    limit: int = 20,
) -> List[OutreachCampaign]:
    """
    Get campaigns where the initial email hasn't been sent yet.
    (status=NEW, current_step=0, has a valid email)
    """
    result = await db.execute(
        select(OutreachCampaign)
        .options(selectinload(OutreachCampaign.lead))
        .join(Lead, Lead.id == OutreachCampaign.lead_id)
        .where(
            OutreachCampaign.status == CampaignStatusEnum.NEW,
            OutreachCampaign.current_step == 0,
            Lead.primary_email.isnot(None),
            Lead.suppressed == False,
        )
        .limit(limit)
    )
    return list(result.scalars().all())

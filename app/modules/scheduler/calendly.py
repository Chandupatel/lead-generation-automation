"""
app/modules/scheduler/calendly.py
Calendly v2 API integration for automated meeting booking.
Handles webhook events: invitee.created, invitee.canceled.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional
from dataclasses import dataclass

import httpx

from app.core.config import settings
from app.core.logging import get_logger
from app.core.metrics import meetings_booked_total, meetings_canceled_total
from app.db.models import Meeting, MeetingStatusEnum, OutreachCampaign, CampaignStatusEnum
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update

logger = get_logger(__name__)

CALENDLY_BASE = "https://api.calendly.com"


@dataclass
class CalendlyEvent:
    event_uri: str
    event_id: str
    invitee_uri: str
    invitee_name: str
    invitee_email: str
    start_time: datetime
    end_time: datetime
    meeting_url: Optional[str]
    cancel_url: Optional[str]
    reschedule_url: Optional[str]


class CalendlyClient:
    """Calendly v2 API client."""

    def __init__(self):
        self._api_key = settings.CALENDLY_API_KEY
        self._headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

    async def get_event(self, event_uri: str) -> Optional[dict]:
        """Fetch event details by URI."""
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(event_uri, headers=self._headers)
                resp.raise_for_status()
                return resp.json().get("resource")
        except Exception as e:
            logger.error("calendly_get_event_failed", uri=event_uri, error=str(e))
            return None

    async def get_invitee(self, invitee_uri: str) -> Optional[dict]:
        """Fetch invitee details by URI."""
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(invitee_uri, headers=self._headers)
                resp.raise_for_status()
                return resp.json().get("resource")
        except Exception as e:
            logger.error("calendly_get_invitee_failed", uri=invitee_uri, error=str(e))
            return None

    def get_booking_url(self, prefill_name: Optional[str] = None, prefill_email: Optional[str] = None) -> str:
        """Generate Calendly booking URL with optional pre-fill parameters."""
        base = settings.CALENDLY_BOOKING_URL
        params = []
        if prefill_name:
            from urllib.parse import quote
            params.append(f"name={quote(prefill_name)}")
        if prefill_email:
            from urllib.parse import quote
            params.append(f"email={quote(prefill_email)}")
        if params:
            return f"{base}?{'&'.join(params)}"
        return base


def parse_calendly_webhook(payload: dict) -> Optional[CalendlyEvent]:
    """Parse Calendly webhook payload into CalendlyEvent."""
    try:
        event_type = payload.get("event")
        data = payload.get("payload", {})
        event_data = data.get("event", {})
        invitee_data = data.get("invitee", {})

        if event_type not in ("invitee.created", "invitee.canceled"):
            return None

        # Parse start time
        start_time_str = event_data.get("start_time", "")
        end_time_str = event_data.get("end_time", "")
        start_time = datetime.fromisoformat(start_time_str.replace("Z", "+00:00")) if start_time_str else datetime.now(tz=timezone.utc)
        end_time = datetime.fromisoformat(end_time_str.replace("Z", "+00:00")) if end_time_str else start_time

        # Meeting URL (conference link)
        meeting_url = None
        for location in event_data.get("location", {}).values() if isinstance(event_data.get("location"), dict) else []:
            if isinstance(location, str) and location.startswith("http"):
                meeting_url = location
                break
        if not meeting_url:
            join_url = event_data.get("location", {})
            if isinstance(join_url, dict):
                meeting_url = join_url.get("join_url") or join_url.get("location")

        event_uri = event_data.get("uri", "")
        event_id = event_uri.split("/")[-1] if event_uri else str(uuid.uuid4())

        return CalendlyEvent(
            event_uri=event_uri,
            event_id=event_id,
            invitee_uri=invitee_data.get("uri", ""),
            invitee_name=invitee_data.get("name", ""),
            invitee_email=invitee_data.get("email", ""),
            start_time=start_time,
            end_time=end_time,
            meeting_url=meeting_url,
            cancel_url=invitee_data.get("cancel_url"),
            reschedule_url=invitee_data.get("reschedule_url"),
        )
    except Exception as e:
        logger.error("calendly_parse_failed", error=str(e))
        return None


async def handle_meeting_booked(
    db: AsyncSession,
    event: CalendlyEvent,
    campaign_id: Optional[uuid.UUID] = None,
    lead_id: Optional[uuid.UUID] = None,
) -> Optional[Meeting]:
    """Record a new meeting booking and update campaign status."""
    if not lead_id or not campaign_id:
        logger.warning("meeting_booked_no_ids", invitee=event.invitee_email)
        return None

    meeting = Meeting(
        lead_id=lead_id,
        campaign_id=campaign_id,
        calendly_event_id=event.event_id,
        calendly_event_uri=event.event_uri,
        invitee_uri=event.invitee_uri,
        scheduled_at=event.start_time,
        duration_minutes=15,
        status=MeetingStatusEnum.CONFIRMED,
        meeting_url=event.meeting_url,
    )
    db.add(meeting)

    # Update campaign status
    await db.execute(
        update(OutreachCampaign)
        .where(OutreachCampaign.id == campaign_id)
        .values(
            status=CampaignStatusEnum.MEETING_BOOKED,
            updated_at=datetime.now(tz=timezone.utc),
        )
    )

    await db.flush()
    meetings_booked_total.inc()

    logger.info(
        "meeting_booked",
        invitee=event.invitee_email,
        scheduled_at=event.start_time.isoformat(),
        campaign_id=str(campaign_id),
    )
    return meeting


async def handle_meeting_canceled(
    db: AsyncSession,
    event: CalendlyEvent,
) -> None:
    """Handle meeting cancellation — reset campaign to interested for rebooking."""
    from sqlalchemy import select
    meeting = await db.scalar(
        select(Meeting).where(Meeting.calendly_event_id == event.event_id)
    )
    if meeting:
        meeting.status = MeetingStatusEnum.CANCELED
        meeting.updated_at = datetime.now(tz=timezone.utc)

        # Revert campaign to interested so we can re-send booking link
        await db.execute(
            update(OutreachCampaign)
            .where(OutreachCampaign.id == meeting.campaign_id)
            .values(
                status=CampaignStatusEnum.INTERESTED,
                updated_at=datetime.now(tz=timezone.utc),
            )
        )
        meetings_canceled_total.inc()
        logger.info("meeting_canceled", event_id=event.event_id)

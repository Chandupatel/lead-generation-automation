"""
app/modules/sheets/sync.py
Google Sheets batch sync for all reporting tabs.
Uses service account credentials. Queues sync tasks via Redis.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, List, Optional

import redis.asyncio as aioredis
from google.oauth2 import service_account
from googleapiclient.discovery import build
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.db.models import (
    CampaignStatusEnum,
    EmailReply,
    EmailSent,
    Lead,
    Meeting,
    OutreachCampaign,
    SuppressionList,
)

logger = get_logger(__name__)

SHEETS_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

SYNC_QUEUE_KEY = "fbip:sheets:sync_queue"

# Sheet tab names
TABS = {
    "all_leads": "All Leads",
    "active_campaigns": "Active Campaigns",
    "interested_leads": "Interested Leads",
    "meetings_booked": "Meetings Booked",
    "campaign_stats": "Campaign Stats",
    "unsubscribes": "Unsubscribes",
}

# Column headers for each tab
HEADERS = {
    "all_leads": [
        "ID", "Company Name", "Website", "Country", "Email", "Phone",
        "Source", "Services", "Employees", "Campaign Status", "Created At",
    ],
    "active_campaigns": [
        "Campaign ID", "Company", "Email", "Country", "Status",
        "Current Step", "Last Contacted", "Next Follow-up",
    ],
    "interested_leads": [
        "Company", "Email", "Country", "Services", "Source",
        "Classified At", "AI Confidence", "Lead ID",
    ],
    "meetings_booked": [
        "Company", "Email", "Country", "Meeting Time", "Status",
        "Meeting URL", "Booked At",
    ],
    "campaign_stats": [
        "Date", "Emails Sent", "Opened", "Replied", "Interested",
        "Not Interested", "Meetings Booked", "Bounced", "Unsubscribed",
        "Open Rate %", "Reply Rate %", "Meeting Rate %",
    ],
    "unsubscribes": [
        "Email", "Domain", "Reason", "Suppressed At",
    ],
}


class SheetsSync:
    def __init__(self):
        self._service = None

    def _get_service(self):
        if self._service is None:
            creds = service_account.Credentials.from_service_account_file(
                settings.GOOGLE_SERVICE_ACCOUNT_FILE,
                scopes=SHEETS_SCOPES,
            )
            self._service = build("sheets", "v4", credentials=creds, cache_discovery=False)
        return self._service

    def _sheet_range(self, tab_name: str, end_col: str = "Z") -> str:
        return f"'{tab_name}'!A1:{end_col}"

    async def full_sync(self, db: AsyncSession) -> None:
        """Run a full sync of all tabs."""
        if not settings.GOOGLE_SHEETS_SPREADSHEET_ID:
            logger.warning("sheets_sync_skipped", reason="no_spreadsheet_id")
            return

        logger.info("sheets_full_sync_start")
        for tab_key in TABS:
            try:
                await self.sync_tab(db, tab_key)
            except Exception as e:
                logger.error("sheets_tab_sync_failed", tab=tab_key, error=str(e))
        logger.info("sheets_full_sync_complete")

    async def sync_tab(self, db: AsyncSession, tab_key: str) -> None:
        """Sync a single tab."""
        if not settings.GOOGLE_SHEETS_SPREADSHEET_ID:
            return

        tab_name = TABS[tab_key]
        rows = await self._fetch_rows(db, tab_key)
        data = [HEADERS[tab_key]] + rows

        service = self._get_service()
        range_name = f"'{tab_name}'!A1"

        try:
            # Clear existing data first
            service.spreadsheets().values().clear(
                spreadsheetId=settings.GOOGLE_SHEETS_SPREADSHEET_ID,
                range=self._sheet_range(tab_name),
            ).execute()

            # Batch update
            service.spreadsheets().values().update(
                spreadsheetId=settings.GOOGLE_SHEETS_SPREADSHEET_ID,
                range=range_name,
                valueInputOption="USER_ENTERED",
                body={"values": data},
            ).execute()

            logger.info("sheets_tab_synced", tab=tab_name, rows=len(rows))

        except Exception as e:
            logger.error("sheets_api_error", tab=tab_name, error=str(e))
            raise

    async def _fetch_rows(self, db: AsyncSession, tab_key: str) -> List[List[Any]]:
        """Fetch data from DB for the given tab."""
        if tab_key == "all_leads":
            return await self._fetch_all_leads(db)
        elif tab_key == "active_campaigns":
            return await self._fetch_active_campaigns(db)
        elif tab_key == "interested_leads":
            return await self._fetch_interested_leads(db)
        elif tab_key == "meetings_booked":
            return await self._fetch_meetings(db)
        elif tab_key == "campaign_stats":
            return await self._fetch_campaign_stats(db)
        elif tab_key == "unsubscribes":
            return await self._fetch_unsubscribes(db)
        return []

    async def _fetch_all_leads(self, db: AsyncSession) -> List[List[Any]]:
        result = await db.execute(
            select(Lead, OutreachCampaign)
            .outerjoin(OutreachCampaign, OutreachCampaign.lead_id == Lead.id)
            .order_by(Lead.created_at.desc())
            .limit(5000)
        )
        rows = []
        for lead, campaign in result.all():
            rows.append([
                str(lead.id),
                lead.company_name,
                lead.website_url,
                lead.country,
                lead.primary_email or "",
                lead.phone or "",
                lead.source_platform,
                ", ".join(lead.services_offered or []),
                lead.employee_count_raw or "",
                campaign.status if campaign else "",
                self._fmt_dt(lead.created_at),
            ])
        return rows

    async def _fetch_active_campaigns(self, db: AsyncSession) -> List[List[Any]]:
        result = await db.execute(
            select(OutreachCampaign, Lead)
            .join(Lead, Lead.id == OutreachCampaign.lead_id)
            .where(
                OutreachCampaign.status.in_([
                    CampaignStatusEnum.CONTACTED.value,
                    CampaignStatusEnum.AWAITING_REPLY.value,
                    CampaignStatusEnum.NEW.value,
                ])
            )
            .order_by(OutreachCampaign.last_contacted_at.desc())
            .limit(1000)
        )
        rows = []
        for campaign, lead in result.all():
            rows.append([
                str(campaign.id),
                lead.company_name,
                lead.primary_email or "",
                lead.country,
                campaign.status,
                campaign.current_step,
                self._fmt_dt(campaign.last_contacted_at),
                self._fmt_dt(campaign.next_followup_at),
            ])
        return rows

    async def _fetch_interested_leads(self, db: AsyncSession) -> List[List[Any]]:
        result = await db.execute(
            select(Lead, OutreachCampaign, EmailReply)
            .join(OutreachCampaign, OutreachCampaign.lead_id == Lead.id)
            .outerjoin(EmailReply, EmailReply.campaign_id == OutreachCampaign.id)
            .where(OutreachCampaign.status == CampaignStatusEnum.INTERESTED)
            .order_by(OutreachCampaign.updated_at.desc())
            .limit(500)
        )
        rows = []
        for lead, campaign, reply in result.all():
            rows.append([
                lead.company_name,
                lead.primary_email or "",
                lead.country,
                ", ".join(lead.services_offered or []),
                lead.source_platform,
                self._fmt_dt(reply.created_at if reply else campaign.updated_at),
                f"{reply.ai_confidence_score:.2f}" if reply and reply.ai_confidence_score else "",
                str(lead.id),
            ])
        return rows

    async def _fetch_meetings(self, db: AsyncSession) -> List[List[Any]]:
        result = await db.execute(
            select(Meeting, Lead)
            .join(Lead, Lead.id == Meeting.lead_id)
            .order_by(Meeting.scheduled_at.desc())
            .limit(200)
        )
        rows = []
        for meeting, lead in result.all():
            rows.append([
                lead.company_name,
                lead.primary_email or "",
                lead.country,
                self._fmt_dt(meeting.scheduled_at),
                meeting.status,
                meeting.meeting_url or "",
                self._fmt_dt(meeting.created_at),
            ])
        return rows

    async def _fetch_campaign_stats(self, db: AsyncSession) -> List[List[Any]]:
        from datetime import date, timedelta
        rows = []
        today = date.today()

        for i in range(30):  # Last 30 days
            day = today - timedelta(days=i)
            day_start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
            day_end = day_start + timedelta(days=1)

            sent = await db.scalar(
                select(func.count(EmailSent.id)).where(
                    EmailSent.sent_at >= day_start, EmailSent.sent_at < day_end
                )
            ) or 0
            opened = await db.scalar(
                select(func.count(EmailSent.id)).where(
                    EmailSent.sent_at >= day_start,
                    EmailSent.sent_at < day_end,
                    EmailSent.open_count > 0,
                )
            ) or 0
            replied = await db.scalar(
                select(func.count(EmailReply.id)).where(
                    EmailReply.received_at >= day_start, EmailReply.received_at < day_end
                )
            ) or 0
            interested = await db.scalar(
                select(func.count(EmailReply.id)).where(
                    EmailReply.received_at >= day_start,
                    EmailReply.received_at < day_end,
                    EmailReply.ai_classification == "interested",
                )
            ) or 0
            not_interested = await db.scalar(
                select(func.count(EmailReply.id)).where(
                    EmailReply.received_at >= day_start,
                    EmailReply.received_at < day_end,
                    EmailReply.ai_classification == "not_interested",
                )
            ) or 0
            meetings = await db.scalar(
                select(func.count(Meeting.id)).where(
                    Meeting.created_at >= day_start, Meeting.created_at < day_end
                )
            ) or 0
            bounced = await db.scalar(
                select(func.count(EmailSent.id)).where(
                    EmailSent.sent_at >= day_start,
                    EmailSent.sent_at < day_end,
                    EmailSent.bounced == True,
                )
            ) or 0
            unsubs = await db.scalar(
                select(func.count(EmailSent.id)).where(
                    EmailSent.sent_at >= day_start,
                    EmailSent.sent_at < day_end,
                    EmailSent.unsubscribed == True,
                )
            ) or 0

            open_rate = round(opened / sent * 100, 1) if sent else 0
            reply_rate = round(replied / sent * 100, 1) if sent else 0
            meeting_rate = round(meetings / sent * 100, 1) if sent else 0

            rows.append([
                day.isoformat(), sent, opened, replied, interested,
                not_interested, meetings, bounced, unsubs,
                open_rate, reply_rate, meeting_rate,
            ])

        return rows

    async def _fetch_unsubscribes(self, db: AsyncSession) -> List[List[Any]]:
        result = await db.execute(
            select(SuppressionList)
            .order_by(SuppressionList.created_at.desc())
            .limit(1000)
        )
        return [
            [s.email, s.domain or "", s.reason, self._fmt_dt(s.created_at)]
            for s in result.scalars().all()
        ]

    @staticmethod
    def _fmt_dt(dt: Optional[datetime]) -> str:
        if not dt:
            return ""
        return dt.strftime("%Y-%m-%d %H:%M UTC")


async def queue_sheets_sync(tab_key: str) -> None:
    """Queue a sheets sync task via Redis (non-blocking)."""
    try:
        r = aioredis.from_url(settings.REDIS_URL)
        await r.rpush(SYNC_QUEUE_KEY, tab_key)
        await r.aclose()
    except Exception as e:
        logger.warning("sheets_sync_queue_failed", tab=tab_key, error=str(e))

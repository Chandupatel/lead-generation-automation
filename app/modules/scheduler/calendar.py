"""
app/modules/scheduler/calendar.py
Google Calendar API integration.
Creates calendar events when meetings are booked via Calendly.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from google.oauth2 import service_account
from googleapiclient.discovery import build

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

CALENDAR_SCOPES = ["https://www.googleapis.com/auth/calendar"]


class GoogleCalendarClient:
    """Creates and manages Google Calendar events for booked meetings."""

    def __init__(self):
        self._service = None

    def _get_service(self):
        if self._service is None:
            creds = service_account.Credentials.from_service_account_file(
                settings.GOOGLE_SERVICE_ACCOUNT_FILE,
                scopes=CALENDAR_SCOPES,
                subject=settings.GMAIL_SENDER_EMAIL,
            )
            self._service = build("calendar", "v3", credentials=creds, cache_discovery=False)
        return self._service

    async def create_meeting_event(
        self,
        summary: str,
        description: str,
        start_time: datetime,
        duration_minutes: int = 15,
        attendee_email: Optional[str] = None,
        meeting_url: Optional[str] = None,
    ) -> Optional[str]:
        """
        Create a Google Calendar event for a booked meeting.
        Returns the event ID or None on failure.
        """
        end_time = start_time + timedelta(minutes=duration_minutes)

        event_body = {
            "summary": summary,
            "description": description,
            "start": {
                "dateTime": start_time.isoformat(),
                "timeZone": "UTC",
            },
            "end": {
                "dateTime": end_time.isoformat(),
                "timeZone": "UTC",
            },
            "reminders": {
                "useDefault": False,
                "overrides": [
                    {"method": "email", "minutes": 60},
                    {"method": "popup", "minutes": 10},
                ],
            },
        }

        if attendee_email:
            event_body["attendees"] = [{"email": attendee_email}]

        if meeting_url:
            event_body["conferenceData"] = {
                "entryPoints": [{"entryPointType": "video", "uri": meeting_url}]
            }

        try:
            service = self._get_service()
            event = service.events().insert(
                calendarId="primary",
                body=event_body,
                sendUpdates="all" if attendee_email else "none",
            ).execute()
            event_id = event.get("id")
            logger.info("calendar_event_created", event_id=event_id, summary=summary)
            return event_id
        except Exception as e:
            logger.error("calendar_create_failed", error=str(e), summary=summary)
            return None

    async def delete_event(self, event_id: str) -> bool:
        """Delete a calendar event (for canceled meetings)."""
        try:
            service = self._get_service()
            service.events().delete(calendarId="primary", eventId=event_id).execute()
            logger.info("calendar_event_deleted", event_id=event_id)
            return True
        except Exception as e:
            logger.error("calendar_delete_failed", event_id=event_id, error=str(e))
            return False


def build_meeting_description(
    company_name: str,
    contact_name: str,
    services: list[str],
    source_platform: str,
    country: str,
    email_thread_summary: str = "",
) -> str:
    """Build a rich meeting description for the calendar event."""
    services_str = ", ".join(services) if services else "Digital Marketing"
    return (
        f"🗓 FBIP Discovery Call\n\n"
        f"Company: {company_name}\n"
        f"Contact: {contact_name}\n"
        f"Services: {services_str}\n"
        f"Source: {source_platform} ({country})\n\n"
        f"Agenda:\n"
        f"1. Their current dev challenges and overflow needs\n"
        f"2. How FBIP's white-label model works\n"
        f"3. Q&A and next steps\n\n"
        f"{'Context: ' + email_thread_summary if email_thread_summary else ''}"
    )

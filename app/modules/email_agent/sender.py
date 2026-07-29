"""
app/modules/email_agent/sender.py
Gmail API email sender with OAuth2, daily rate limiting,
open-tracking pixels, and unsubscribe link injection.
"""
from __future__ import annotations

import base64
import hashlib
import random
import re
import time
import uuid
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, make_msgid
from typing import Optional

import redis.asyncio as aioredis
from google.oauth2.credentials import Credentials
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from tenacity import retry, stop_after_attempt, wait_exponential

from app.core.config import settings
from app.core.logging import get_logger
from app.core.metrics import daily_send_gauge, emails_sent_total
from app.core.security import generate_unsubscribe_token

logger = get_logger(__name__)

DAILY_SEND_COUNTER_KEY = "fbip:email:daily_sent:{date}"
SCOPES = ["https://www.googleapis.com/auth/gmail.send"]


class EmailSender:
    """
    Sends emails via Gmail API with:
    - Daily send limit enforcement
    - Human-like random delays
    - Open-tracking pixel injection
    - Unsubscribe link injection
    - CAN-SPAM compliant footer
    """

    def __init__(self, redis_client: aioredis.Redis):
        self._redis = redis_client
        self._gmail_service = None

    def _get_gmail_service(self):
        """Lazy-load Gmail API service."""
        if self._gmail_service is None:
            try:
                creds = service_account.Credentials.from_service_account_file(
                    settings.GOOGLE_SERVICE_ACCOUNT_FILE,
                    scopes=SCOPES,
                    subject=settings.GMAIL_SENDER_EMAIL,
                )
                self._gmail_service = build("gmail", "v1", credentials=creds, cache_discovery=False)
            except Exception as e:
                logger.error("gmail_service_init_failed", error=str(e))
                raise
        return self._gmail_service

    async def get_daily_sent_count(self) -> int:
        """Get today's sent email count from Redis."""
        from datetime import date
        key = DAILY_SEND_COUNTER_KEY.format(date=date.today().isoformat())
        count = await self._redis.get(key)
        return int(count) if count else 0

    async def increment_daily_count(self) -> int:
        """Increment and return today's sent count. Expires at midnight."""
        from datetime import date, datetime, timedelta, timezone
        key = DAILY_SEND_COUNTER_KEY.format(date=date.today().isoformat())
        count = await self._redis.incr(key)
        # Set TTL to end of day if this is the first increment
        if count == 1:
            now = datetime.now(tz=timezone.utc)
            midnight = (now + timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            ttl = int((midnight - now).total_seconds())
            await self._redis.expire(key, ttl)
        daily_send_gauge.set(count)
        return count

    async def can_send_today(self) -> bool:
        current = await self.get_daily_sent_count()
        return current < settings.EMAIL_DAILY_LIMIT

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=60, min=60, max=900),
        reraise=True,
    )
    async def send_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        lead_id: str,
        campaign_id: str,
        email_type: str = "initial",
        first_name: Optional[str] = None,
        in_reply_to: Optional[str] = None,  # For threading follow-ups
        references: Optional[str] = None,
        is_gdpr_country: bool = False,  # BUG-004 fix: controls GDPR footer injection
    ) -> str:
        """
        Send a single email. Returns the Gmail Message-ID.
        Raises RuntimeError if daily limit is reached.
        """
        if not await self.can_send_today():
            raise RuntimeError(
                f"Daily email limit ({settings.EMAIL_DAILY_LIMIT}) reached"
            )

        # Build email
        msg = self._build_message(
            to_email=to_email,
            subject=subject,
            body=body,
            lead_id=lead_id,
            campaign_id=campaign_id,
            first_name=first_name,
            in_reply_to=in_reply_to,
            references=references,
        )

        try:
            service = self._get_gmail_service()
            raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
            result = service.users().messages().send(
                userId="me", body={"raw": raw}
            ).execute()

            message_id = result.get("id", "")
            await self.increment_daily_count()

            emails_sent_total.labels(type=email_type).inc()
            logger.info(
                "email_sent",
                to=to_email,
                subject=subject[:50],
                message_id=message_id,
                email_type=email_type,
            )

            # Human-like delay before returning
            delay = random.uniform(
                settings.EMAIL_MIN_DELAY_SECONDS,
                settings.EMAIL_MAX_DELAY_SECONDS,
            )
            logger.debug("email_delay", seconds=delay)
            time.sleep(delay)  # Blocking is intentional here (Celery task context)

            return message_id

        except HttpError as e:
            logger.error("gmail_send_error", error=str(e), to=to_email)
            if e.resp.status in (429, 503):
                raise  # Trigger retry
            raise RuntimeError(f"Gmail API error: {e}") from e

    def _build_message(
        self,
        to_email: str,
        subject: str,
        body: str,
        lead_id: str,
        campaign_id: str,
        first_name: Optional[str],
        in_reply_to: Optional[str],
        references: Optional[str],
    ) -> MIMEMultipart:
        """Build a MIME email with tracking pixel and unsubscribe link."""
        msg = MIMEMultipart("alternative")

        msg["From"] = formataddr((settings.GMAIL_SENDER_NAME, settings.GMAIL_SENDER_EMAIL))
        msg["To"] = to_email
        msg["Subject"] = subject
        msg["Message-ID"] = make_msgid(domain=settings.GMAIL_SENDER_EMAIL.split("@")[1])

        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = references or in_reply_to

        # Generate unsubscribe token
        unsub_token = generate_unsubscribe_token(to_email, lead_id)
        unsub_url = f"{settings.EMAIL_UNSUBSCRIBE_BASE_URL}?token={unsub_token}&lid={lead_id}"

        # Tracking pixel URL
        tracking_url = (
            f"{settings.EMAIL_UNSUBSCRIBE_BASE_URL.replace('/unsubscribe', '/track')}"
            f"?cid={campaign_id}&lid={lead_id}&type=open"
        )

        # Plain text version (with optional GDPR footer using real unsub_url)
        plain_body = self._add_footer_plain(body, unsub_url, first_name, is_gdpr_country)
        msg.attach(MIMEText(plain_body, "plain", "utf-8"))

        # HTML version with tracking pixel
        html_body = self._build_html(body, unsub_url, tracking_url, first_name, is_gdpr_country)
        msg.attach(MIMEText(html_body, "html", "utf-8"))

        # RFC 2369 unsubscribe header
        msg["List-Unsubscribe"] = f"<{unsub_url}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"

        return msg

    def _add_footer_plain(
        self, body: str, unsub_url: str, first_name: Optional[str], is_gdpr: bool = False
    ) -> str:
        salutation = f"Hi {first_name}," if first_name else "Hi,"
        footer = (
            f"\n\n---\n"
            f"FBIP | White-Label Development Partners\n"
            f"{settings.FBIP_COMPANY_ADDRESS}\n\n"
            f"To unsubscribe from future emails: {unsub_url}"
        )
        if is_gdpr:
            # BUG-004 fix: GDPR disclosure with real unsubscribe URL substituted here
            footer += (
                f"\n\nThis email was sent by FBIP. Your business contact details "
                f"were sourced from a public business directory and are processed on the "
                f"lawful basis of legitimate interest (GDPR Art. 6(1)(f)) for B2B "
                f"outreach purposes. You have the right to object to this processing at "
                f"any time. To unsubscribe or request erasure of your data: {unsub_url}"
            )
        return f"{salutation}\n\n{body}{footer}"

    def _build_html(
        self,
        body: str,
        unsub_url: str,
        tracking_url: str,
        first_name: Optional[str],
        is_gdpr: bool = False,
    ) -> str:
        salutation = f"Hi {first_name}," if first_name else "Hi,"
        body_html = body.replace("\n", "<br>")

        return f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="font-family: Arial, sans-serif; font-size: 15px; color: #333; line-height: 1.6; max-width: 600px; margin: 0 auto; padding: 20px;">
  <p>{salutation}</p>
  <p>{body_html}</p>
  <br>
  <p style="color: #666; font-size: 13px;">
    Best,<br>
    <strong>{settings.GMAIL_SENDER_NAME}</strong><br>
    FBIP | White-Label Development Partners
  </p>
  <hr style="border: none; border-top: 1px solid #eee; margin: 20px 0;">
  <p style="color: #999; font-size: 11px; text-align: center;">
    {settings.FBIP_COMPANY_ADDRESS}<br>
    <a href="{unsub_url}" style="color: #999;">Unsubscribe</a>
  </p>
  <img src="{tracking_url}" width="1" height="1" alt="" style="display:none;">
</body>
</html>"""

    def compute_body_hash(self, body: str) -> str:
        return hashlib.sha256(body.encode()).hexdigest()

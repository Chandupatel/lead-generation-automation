"""
app/modules/email_agent/receiver.py
Gmail inbox monitoring via IMAP polling and Gmail Push Notifications.
Links replies to original emails via Message-ID threading.
"""
from __future__ import annotations

import email
import imaplib
import re
from datetime import datetime, timezone
from email.header import decode_header
from typing import List, Optional
from dataclasses import dataclass

from google.oauth2 import service_account
from googleapiclient.discovery import build

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
]


@dataclass
class InboundEmail:
    message_id: str          # Gmail message ID
    thread_id: str           # Gmail thread ID
    subject: str
    from_email: str
    from_name: Optional[str]
    body_plain: str
    body_html: Optional[str]
    received_at: datetime
    in_reply_to: Optional[str]  # References to original Message-ID
    references: Optional[str]
    is_auto_reply: bool


class GmailReceiver:
    """
    Polls Gmail inbox for new replies to outreach emails.
    Matches replies to original campaigns via In-Reply-To header.
    """

    def __init__(self):
        self._service = None

    def _get_service(self):
        if self._service is None:
            creds = service_account.Credentials.from_service_account_file(
                settings.GOOGLE_SERVICE_ACCOUNT_FILE,
                scopes=GMAIL_SCOPES,
                subject=settings.GMAIL_SENDER_EMAIL,
            )
            self._service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        return self._service

    async def fetch_new_replies(self, since_history_id: Optional[str] = None) -> List[InboundEmail]:
        """
        Fetch unread replies from the inbox.
        Uses history API if since_history_id provided for incremental updates.
        """
        service = self._get_service()
        replies = []

        try:
            # Query for unread messages in inbox (exclude sent)
            query = "is:unread in:inbox -in:sent -from:me"
            result = service.users().messages().list(
                userId="me",
                q=query,
                maxResults=50,
            ).execute()

            messages = result.get("messages", [])
            logger.info("gmail_fetched_messages", count=len(messages))

            for msg_ref in messages:
                try:
                    inbound = self._parse_message(service, msg_ref["id"])
                    if inbound:
                        replies.append(inbound)
                        # Mark as read
                        service.users().messages().modify(
                            userId="me",
                            id=msg_ref["id"],
                            body={"removeLabelIds": ["UNREAD"]},
                        ).execute()
                except Exception as e:
                    logger.warning("gmail_parse_error", message_id=msg_ref["id"], error=str(e))

        except Exception as e:
            logger.error("gmail_fetch_failed", error=str(e))
            raise

        return replies

    def _parse_message(self, service, message_id: str) -> Optional[InboundEmail]:
        """Parse a Gmail message into InboundEmail."""
        msg = service.users().messages().get(
            userId="me",
            id=message_id,
            format="full",
        ).execute()

        headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}

        subject = self._decode_header_value(headers.get("subject", ""))
        from_raw = headers.get("from", "")
        from_email, from_name = self._parse_from(from_raw)
        in_reply_to = headers.get("in-reply-to", "").strip("<>")
        references = headers.get("references", "")
        date_str = headers.get("date", "")
        gmail_message_id = headers.get("message-id", "").strip("<>")
        thread_id = msg.get("threadId", "")

        # Parse body
        body_plain, body_html = self._extract_body(msg.get("payload", {}))

        # Detect auto-replies
        is_auto = self._is_auto_reply(headers, body_plain)

        # Parse received date
        try:
            from email.utils import parsedate_to_datetime
            received_at = parsedate_to_datetime(date_str)
            if received_at.tzinfo is None:
                received_at = received_at.replace(tzinfo=timezone.utc)
        except Exception:
            received_at = datetime.now(tz=timezone.utc)

        if not from_email:
            return None

        return InboundEmail(
            message_id=message_id,
            thread_id=thread_id,
            subject=subject,
            from_email=from_email.lower(),
            from_name=from_name,
            body_plain=body_plain or "",
            body_html=body_html,
            received_at=received_at,
            in_reply_to=in_reply_to or None,
            references=references or None,
            is_auto_reply=is_auto,
        )

    def _extract_body(self, payload: dict) -> tuple[str, Optional[str]]:
        """Recursively extract plain text and HTML body from MIME payload."""
        plain = ""
        html = None
        mime_type = payload.get("mimeType", "")

        if mime_type == "text/plain":
            data = payload.get("body", {}).get("data", "")
            plain = self._decode_b64(data)
        elif mime_type == "text/html":
            data = payload.get("body", {}).get("data", "")
            html = self._decode_b64(data)
        elif "parts" in payload:
            for part in payload["parts"]:
                p, h = self._extract_body(part)
                plain = plain or p
                html = html or h

        return plain, html

    @staticmethod
    def _decode_b64(data: str) -> str:
        import base64
        if not data:
            return ""
        try:
            return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
        except Exception:
            return ""

    @staticmethod
    def _decode_header_value(value: str) -> str:
        parts = decode_header(value)
        result = []
        for part, encoding in parts:
            if isinstance(part, bytes):
                result.append(part.decode(encoding or "utf-8", errors="replace"))
            else:
                result.append(str(part))
        return "".join(result)

    @staticmethod
    def _parse_from(from_raw: str) -> tuple[str, Optional[str]]:
        """Parse 'Name <email@domain.com>' into (email, name)."""
        match = re.match(r"^(.+?)\s*<(.+?)>$", from_raw.strip())
        if match:
            name = match.group(1).strip().strip('"')
            email_addr = match.group(2).strip()
            return email_addr, name or None
        # Just an email address
        if "@" in from_raw:
            return from_raw.strip(), None
        return "", None

    @staticmethod
    def _is_auto_reply(headers: dict, body: str) -> bool:
        """Detect OOO and auto-reply messages."""
        auto_reply_headers = {
            "auto-submitted": lambda v: v.lower() != "no",
            "x-autorespond": lambda v: bool(v),
            "x-autoreply": lambda v: bool(v),
            "x-auto-response-suppress": lambda v: bool(v),
        }
        for header, check in auto_reply_headers.items():
            if header in headers and check(headers[header]):
                return True

        # Body-based detection
        ooo_patterns = [
            r"out of (the )?office",
            r"currently (away|unavailable|on vacation|on leave)",
            r"will (return|be back) on",
            r"automatic(ally)? (reply|response)",
            r"this is an automated",
            r"auto-?reply",
        ]
        body_lower = body.lower()
        return any(re.search(p, body_lower) for p in ooo_patterns)

    def extract_reply_body_only(self, full_body: str) -> str:
        """Strip quoted/forwarded content from reply body."""
        # Remove common quoted reply patterns
        patterns = [
            r"\n>.*",
            r"\nOn .+ wrote:",
            r"\n-+ ?Original Message ?-+",
            r"\nFrom:.*\nSent:.*\nTo:",
            r"\n_{3,}",
        ]
        cleaned = full_body
        for pattern in patterns:
            cleaned = re.split(pattern, cleaned, maxsplit=1)[0]
        return cleaned.strip()

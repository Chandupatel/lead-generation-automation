"""
app/modules/email_agent/notifications.py
Slack notifications for sales alerts, ops alerts, and meeting briefings.
"""
from __future__ import annotations

import json
from typing import Optional

import httpx

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

SLACK_API_URL = "https://slack.com/api/chat.postMessage"

SEVERITY_EMOJI = {
    "critical": "🚨",
    "high": "⚠️",
    "medium": "🔔",
    "low": "ℹ️",
    "success": "✅",
}


async def send_slack_alert(
    channel: str,
    message: str,
    severity: str = "medium",
    blocks: Optional[list] = None,
) -> bool:
    """Send a Slack message to a channel."""
    if not settings.SLACK_BOT_TOKEN:
        logger.debug("slack_not_configured", message=message[:100])
        return False

    emoji = SEVERITY_EMOJI.get(severity, "🔔")
    payload: dict = {
        "channel": channel,
        "text": f"{emoji} {message}",
    }
    if blocks:
        payload["blocks"] = blocks

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                SLACK_API_URL,
                headers={
                    "Authorization": f"Bearer {settings.SLACK_BOT_TOKEN}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            data = response.json()
            if not data.get("ok"):
                logger.warning("slack_send_failed", error=data.get("error"), channel=channel)
                return False
            return True
    except Exception as e:
        logger.error("slack_request_failed", error=str(e))
        return False


async def send_meeting_briefing(
    company_name: str,
    contact_name: str,
    services: list[str],
    source: str,
    country: str,
    meeting_time: str,
    email_summary: str,
    calendly_url: Optional[str] = None,
) -> bool:
    """Send a structured pre-meeting briefing to the sales Slack channel."""
    services_str = ", ".join(services) if services else "Digital Marketing"

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "🗓 New Meeting Booked"},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Company:*\n{company_name}"},
                {"type": "mrkdwn", "text": f"*Contact:*\n{contact_name}"},
                {"type": "mrkdwn", "text": f"*Services:*\n{services_str}"},
                {"type": "mrkdwn", "text": f"*Source:*\n{source} ({country})"},
                {"type": "mrkdwn", "text": f"*Meeting Time:*\n{meeting_time}"},
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Email Thread Summary:*\n{email_summary}",
            },
        },
    ]

    if calendly_url:
        blocks.append({
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "View Calendly Event"},
                    "url": calendly_url,
                }
            ],
        })

    return await send_slack_alert(
        channel=settings.SLACK_SALES_CHANNEL,
        message=f"New meeting booked with {company_name} — {meeting_time}",
        severity="success",
        blocks=blocks,
    )


async def send_human_escalation_alert(
    company_name: str,
    lead_id: str,
    reason: str,
    reply_preview: str,
) -> bool:
    """Alert the sales team to manually handle a reply."""
    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "👀 Reply Needs Human Review"},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Company:*\n{company_name}"},
                {"type": "mrkdwn", "text": f"*Lead ID:*\n`{lead_id}`"},
                {"type": "mrkdwn", "text": f"*Reason:*\n{reason}"},
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Reply Preview:*\n```{reply_preview[:400]}```",
            },
        },
    ]
    return await send_slack_alert(
        channel=settings.SLACK_SALES_CHANNEL,
        message=f"Manual review needed: reply from {company_name}",
        severity="high",
        blocks=blocks,
    )


async def send_daily_summary(stats: dict) -> bool:
    """Send daily campaign summary to ops channel."""
    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "📊 Daily Campaign Summary"},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Emails Sent:*\n{stats.get('sent', 0)}"},
                {"type": "mrkdwn", "text": f"*Opens:*\n{stats.get('opens', 0)}"},
                {"type": "mrkdwn", "text": f"*Replies:*\n{stats.get('replies', 0)}"},
                {"type": "mrkdwn", "text": f"*Interested:*\n{stats.get('interested', 0)}"},
                {"type": "mrkdwn", "text": f"*Meetings Booked:*\n{stats.get('meetings', 0)}"},
                {"type": "mrkdwn", "text": f"*New Leads:*\n{stats.get('new_leads', 0)}"},
            ],
        },
    ]
    return await send_slack_alert(
        channel=settings.SLACK_OPS_CHANNEL,
        message="Daily campaign summary",
        severity="low",
        blocks=blocks,
    )

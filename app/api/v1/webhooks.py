"""
app/api/v1/webhooks.py
Inbound webhook endpoints:
- Calendly booking/cancellation events
- Gmail Pub/Sub reply notifications
- One-click unsubscribe handler
- Open-tracking pixel
"""
from __future__ import annotations

import base64
import json
import uuid
from typing import Any, Dict

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.security import verify_calendly_signature, verify_unsubscribe_token
from app.db.models import Lead, Meeting, OutreachCampaign
from app.db.session import get_db
from app.modules.email_agent.deliverability import handle_unsubscribe, track_email_open
from app.modules.email_agent.notifications import send_meeting_briefing
from app.modules.scheduler.calendly import (
    handle_meeting_booked,
    handle_meeting_canceled,
    parse_calendly_webhook,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/webhooks", tags=["Webhooks"])

# 1x1 transparent GIF for open tracking
TRACKING_PIXEL = base64.b64decode(
    "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
)


@router.post("/calendly")
async def calendly_webhook(
    request: Request,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
):
    """
    Receive Calendly webhook events.
    Verifies HMAC signature before processing.
    """
    body_bytes = await request.body()
    signature = request.headers.get("Calendly-Webhook-Signature", "")

    if not verify_calendly_signature(body_bytes, signature):
        logger.warning("calendly_invalid_signature")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")

    try:
        payload = json.loads(body_bytes)
    except json.JSONDecodeError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON")

    event_type = payload.get("event", "")
    logger.info("calendly_webhook_received", event_type=event_type)

    event = parse_calendly_webhook(payload)
    if not event:
        return {"received": True, "processed": False}

    if event_type == "invitee.created":
        # Find lead by email
        lead = await db.scalar(
            select(Lead).where(Lead.primary_email == event.invitee_email.lower())
        )
        campaign = None
        if lead:
            campaign = await db.scalar(
                select(OutreachCampaign)
                .where(OutreachCampaign.lead_id == lead.id)
                .order_by(OutreachCampaign.updated_at.desc())
                .limit(1)
            )

        meeting = await handle_meeting_booked(
            db,
            event,
            campaign_id=campaign.id if campaign else None,
            lead_id=lead.id if lead else None,
        )

        if meeting and lead and campaign:
            # Send Slack briefing asynchronously
            background.add_task(
                send_meeting_briefing,
                company_name=lead.company_name,
                contact_name=event.invitee_name,
                services=lead.services_offered or [],
                source=lead.source_platform,
                country=lead.country,
                meeting_time=event.start_time.strftime("%Y-%m-%d %H:%M UTC"),
                email_summary="Meeting booked via automated outreach pipeline",
                calendly_url=event.event_uri,
            )
            # Sync sheets
            from app.modules.sheets.sync import queue_sheets_sync
            background.add_task(queue_sheets_sync, "meetings_booked")

    elif event_type == "invitee.canceled":
        await handle_meeting_canceled(db, event)

    return {"received": True, "event": event_type}


@router.post("/gmail")
async def gmail_pubsub_webhook(
    request: Request,
    background: BackgroundTasks,
    token: str = Query(...),
):
    """
    Receive Gmail Pub/Sub push notifications for new emails.
    Token verified before processing.
    """
    from app.core.security import verify_gmail_pubsub_token
    if not verify_gmail_pubsub_token(token):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")

    # The actual email fetch is done by the polling task
    # This just wakes up the classifier immediately
    from app.workers.tasks.ai_tasks import poll_inbox_task
    background.add_task(poll_inbox_task.apply_async)

    return {"received": True}


@router.get("/unsubscribe")
async def unsubscribe(
    token: str = Query(...),
    lid: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    """
    One-click unsubscribe handler. GDPR/CAN-SPAM compliant.
    Called when a recipient clicks the unsubscribe link in any email.
    """
    try:
        lead_uuid = uuid.UUID(lid)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid lead ID")

    lead = await db.get(Lead, lead_uuid)
    if not lead:
        raise HTTPException(status_code=404, detail="Not found")

    if not lead.primary_email:
        raise HTTPException(status_code=400, detail="No email on file")

    # Verify the HMAC token
    if not verify_unsubscribe_token(lead.primary_email, lid, token):
        raise HTTPException(status_code=401, detail="Invalid unsubscribe token")

    if not lead.suppressed:
        await handle_unsubscribe(db, lead.primary_email, lead_uuid)

    # Return a simple confirmation page
    html = """
    <!DOCTYPE html>
    <html>
    <head><title>Unsubscribed</title>
    <style>body{font-family:Arial,sans-serif;max-width:500px;margin:80px auto;text-align:center;color:#333}</style>
    </head>
    <body>
      <h2>✅ You've been unsubscribed</h2>
      <p>You've been removed from our outreach list and won't receive any further emails from us.</p>
      <p style="color:#888;font-size:13px">FBIP | White-Label Development Partners</p>
    </body>
    </html>
    """
    return Response(content=html, media_type="text/html")


@router.get("/track")
async def track_open(
    cid: str = Query(...),  # campaign_id
    lid: str = Query(...),  # lead_id
    type: str = Query(default="open"),
    db: AsyncSession = Depends(get_db),
):
    """
    Email open tracking pixel endpoint.
    Returns a 1x1 transparent GIF and records the open event.
    """
    try:
        campaign_uuid = uuid.UUID(cid)
        lead_uuid = uuid.UUID(lid)
        if type == "open":
            await track_email_open(db, campaign_uuid, lead_uuid)
    except Exception:
        pass  # Never fail on tracking

    return Response(
        content=TRACKING_PIXEL,
        media_type="image/gif",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )

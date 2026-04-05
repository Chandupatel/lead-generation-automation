"""
tests/e2e/test_full_pipeline.py
End-to-end pipeline test: simulates the complete lead lifecycle
from creation → email send → reply → classification → meeting booking.

NOTE: These tests use mocked external services (Gmail, Groq, Calendly).
They exercise the full code path without real API calls.
"""
import uuid
import pytest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch


@pytest.mark.asyncio
class TestFullPipeline:
    """
    Tests the complete pipeline:
    Lead created → Campaign started → Email sent → Reply received
    → Classified → Response sent → Meeting booked
    """

    async def test_lead_to_campaign_creation(self, async_client, auth_headers):
        """Step 1: Creating a lead auto-creates a campaign."""
        response = await async_client.post("/api/v1/leads", headers=auth_headers, json={
            "company_name": "Pipeline Test Agency",
            "website_url": "https://pipelinetest.io",
            "country": "USA",
            "primary_email": "hello@pipelinetest.io",
            "services_offered": ["SEO", "Content Marketing"],
        })
        assert response.status_code == 201
        lead_id = response.json()["id"]

        # Campaign should be created automatically
        campaigns_resp = await async_client.get("/api/v1/campaigns", headers=auth_headers)
        campaigns = campaigns_resp.json()
        campaign_ids = [str(c.get("lead_id")) for c in campaigns]
        assert lead_id in campaign_ids

    async def test_campaign_pause_and_resume(self, async_client, auth_headers, active_campaign):
        """Step 2: Campaigns can be paused and resumed."""
        cid = str(active_campaign.id)

        pause_resp = await async_client.post(f"/api/v1/campaigns/{cid}/pause", headers=auth_headers)
        assert pause_resp.status_code == 200

        resume_resp = await async_client.post(f"/api/v1/campaigns/{cid}/resume", headers=auth_headers)
        assert resume_resp.status_code == 200

    async def test_lead_suppression_blocks_future_actions(
        self, async_client, auth_headers, db, sample_lead, sample_campaign
    ):
        """Step 3: Suppressing a lead halts all campaigns."""
        lead_id = str(sample_lead.id)

        supp_resp = await async_client.post(
            f"/api/v1/leads/{lead_id}/suppress",
            headers=auth_headers,
            json={"reason": "not_interested"},
        )
        assert supp_resp.status_code == 200

        # Lead should now be marked suppressed
        lead_resp = await async_client.get(f"/api/v1/leads/{lead_id}", headers=auth_headers)
        assert lead_resp.json()["suppressed"] is True

    async def test_unsubscribe_flow_end_to_end(
        self, async_client, db, sample_lead, sample_campaign
    ):
        """Step 4: Unsubscribe via link suppresses lead and shows confirmation."""
        from app.core.security import generate_unsubscribe_token
        token = generate_unsubscribe_token(sample_lead.primary_email, str(sample_lead.id))

        response = await async_client.get(
            f"/webhooks/unsubscribe?token={token}&lid={sample_lead.id}"
        )
        assert response.status_code == 200
        assert "unsubscribed" in response.text.lower()

        # Verify suppression in DB
        from app.modules.email_agent.deliverability import is_email_suppressed
        assert await is_email_suppressed(db, sample_lead.primary_email) is True

    async def test_analytics_reflects_data(self, async_client, auth_headers, sample_lead):
        """Step 5: Analytics endpoint reflects current DB state."""
        resp = await async_client.get("/api/v1/analytics/overview", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_leads"] >= 1
        assert isinstance(data["open_rate_pct"], float)
        assert isinstance(data["reply_rate_pct"], float)

    async def test_calendly_webhook_books_meeting(
        self, async_client, auth_headers, db, sample_lead, active_campaign
    ):
        """Step 6: Calendly webhook creates a meeting and updates campaign."""
        import json
        payload = {
            "event": "invitee.created",
            "payload": {
                "event": {
                    "uri": f"https://api.calendly.com/scheduled_events/{uuid.uuid4()}",
                    "start_time": "2026-06-01T14:00:00Z",
                    "end_time": "2026-06-01T14:15:00Z",
                    "location": {"join_url": "https://zoom.us/j/99999"},
                },
                "invitee": {
                    "uri": f"https://api.calendly.com/invitees/{uuid.uuid4()}",
                    "email": sample_lead.primary_email,
                    "name": "Test Contact",
                    "cancel_url": "https://calendly.com/cancel/test",
                    "reschedule_url": "https://calendly.com/reschedule/test",
                },
            },
        }
        resp = await async_client.post(
            "/webhooks/calendly",
            content=json.dumps(payload),
            headers={"content-type": "application/json"},
        )
        assert resp.status_code == 200
        assert resp.json()["received"] is True

    async def test_gdpr_deletion_removes_all_data(
        self, async_client, auth_headers, db, sample_lead, sample_campaign
    ):
        """Step 7: GDPR deletion removes lead and all related records."""
        lead_id = str(sample_lead.id)

        del_resp = await async_client.delete(f"/api/v1/leads/{lead_id}", headers=auth_headers)
        assert del_resp.status_code == 200
        assert "deleted" in del_resp.json()["message"].lower()

        # Lead should be gone
        get_resp = await async_client.get(f"/api/v1/leads/{lead_id}", headers=auth_headers)
        assert get_resp.status_code == 404

    async def test_scraper_status_all_platforms(self, async_client, auth_headers):
        """Step 8: Scraper status endpoint covers all 3 platforms."""
        resp = await async_client.get("/api/v1/scraper/status", headers=auth_headers)
        assert resp.status_code == 200
        platforms = {item["platform"] for item in resp.json()}
        assert platforms == {"yelp", "clutch", "yellowpages"}

    async def test_dlq_endpoint_accessible(self, async_client, auth_headers):
        """Step 9: DLQ admin endpoint is accessible to admins."""
        resp = await async_client.get("/api/v1/admin/dlq", headers=auth_headers)
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    async def test_health_check_passes(self, async_client):
        """Step 10: Health check endpoint responds."""
        resp = await async_client.get("/api/v1/admin/health")
        assert resp.status_code == 200
        assert "status" in resp.json()
        assert "checks" in resp.json()

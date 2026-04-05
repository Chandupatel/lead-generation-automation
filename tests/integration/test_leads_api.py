"""
tests/integration/test_leads_api.py
Integration tests for Lead management API endpoints.
Tests auth, RBAC, validation, deduplication, and GDPR deletion.
"""
import pytest
import uuid
from httpx import AsyncClient


@pytest.mark.asyncio
class TestAuthFlow:
    async def test_login_success(self, async_client: AsyncClient, admin_user):
        response = await async_client.post("/api/v1/auth/login", json={
            "email": "admin@fbip.co",
            "password": "supersecretpassword123",
        })
        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert data["token_type"] == "bearer"

    async def test_login_wrong_password(self, async_client: AsyncClient, admin_user):
        response = await async_client.post("/api/v1/auth/login", json={
            "email": "admin@fbip.co",
            "password": "wrongpassword",
        })
        assert response.status_code == 401

    async def test_get_me(self, async_client: AsyncClient, admin_user, auth_headers):
        response = await async_client.get("/api/v1/auth/me", headers=auth_headers)
        assert response.status_code == 200
        assert response.json()["email"] == "admin@fbip.co"

    async def test_unauthenticated_rejected(self, async_client: AsyncClient):
        response = await async_client.get("/api/v1/leads")
        assert response.status_code == 401


@pytest.mark.asyncio
class TestLeadsAPI:
    async def test_list_leads_empty(self, async_client: AsyncClient, auth_headers):
        response = await async_client.get("/api/v1/leads", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert "total" in data

    async def test_list_leads_with_data(self, async_client: AsyncClient, auth_headers, sample_lead):
        response = await async_client.get("/api/v1/leads", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["total"] >= 1

    async def test_create_lead_success(self, async_client: AsyncClient, auth_headers):
        response = await async_client.post("/api/v1/leads", headers=auth_headers, json={
            "company_name": "Test Agency Ltd",
            "website_url": "https://testagency.com",
            "country": "USA",
            "primary_email": "hello@testagency.com",
            "source_platform": "manual",
            "services_offered": ["SEO", "PPC"],
        })
        assert response.status_code == 201
        data = response.json()
        assert data["company_name"] == "Test Agency Ltd"
        assert "id" in data

    async def test_create_lead_duplicate_rejected(self, async_client: AsyncClient, auth_headers, sample_lead):
        # Try to create same lead again
        response = await async_client.post("/api/v1/leads", headers=auth_headers, json={
            "company_name": "Apex Digital Marketing",
            "website_url": "https://apexdigital.io",
            "country": "USA",
            "primary_email": "hello@apexdigital.io",
        })
        assert response.status_code == 409

    async def test_create_lead_invalid_country(self, async_client: AsyncClient, auth_headers):
        response = await async_client.post("/api/v1/leads", headers=auth_headers, json={
            "company_name": "Bad Country",
            "website_url": "https://test.com",
            "country": "INVALID",
        })
        assert response.status_code == 422

    async def test_get_lead_by_id(self, async_client: AsyncClient, auth_headers, sample_lead):
        response = await async_client.get(f"/api/v1/leads/{sample_lead.id}", headers=auth_headers)
        assert response.status_code == 200
        assert response.json()["company_name"] == "Apex Digital Marketing"

    async def test_get_lead_not_found(self, async_client: AsyncClient, auth_headers):
        fake_id = uuid.uuid4()
        response = await async_client.get(f"/api/v1/leads/{fake_id}", headers=auth_headers)
        assert response.status_code == 404

    async def test_filter_by_country(self, async_client: AsyncClient, auth_headers, sample_lead):
        response = await async_client.get("/api/v1/leads?country=USA", headers=auth_headers)
        assert response.status_code == 200
        items = response.json()["items"]
        assert all(item["country"] == "USA" for item in items)

    async def test_search_by_company_name(self, async_client: AsyncClient, auth_headers, sample_lead):
        response = await async_client.get("/api/v1/leads?search=Apex", headers=auth_headers)
        assert response.status_code == 200
        items = response.json()["items"]
        assert any("Apex" in item["company_name"] for item in items)

    async def test_suppress_lead(self, async_client: AsyncClient, auth_headers, sample_lead, sample_campaign):
        response = await async_client.post(
            f"/api/v1/leads/{sample_lead.id}/suppress",
            headers=auth_headers,
            json={"reason": "manual", "notes": "Not relevant"},
        )
        assert response.status_code == 200
        assert "suppressed" in response.json()["message"].lower()

    async def test_delete_lead_gdpr(self, async_client: AsyncClient, auth_headers, sample_lead):
        response = await async_client.delete(
            f"/api/v1/leads/{sample_lead.id}",
            headers=auth_headers,
        )
        assert response.status_code == 200
        assert "deleted" in response.json()["message"].lower()

        # Verify it's gone
        get_response = await async_client.get(
            f"/api/v1/leads/{sample_lead.id}", headers=auth_headers
        )
        assert get_response.status_code == 404

    async def test_rbac_read_only_cannot_delete(self, async_client: AsyncClient, manager_headers, sample_lead):
        # Manager can read but not delete (delete requires admin)
        response = await async_client.delete(
            f"/api/v1/leads/{sample_lead.id}",
            headers=manager_headers,
        )
        assert response.status_code == 403

    async def test_pagination(self, async_client: AsyncClient, auth_headers):
        response = await async_client.get(
            "/api/v1/leads?page=1&page_size=10", headers=auth_headers
        )
        assert response.status_code == 200
        data = response.json()
        assert data["page"] == 1
        assert data["page_size"] == 10
        assert "pages" in data


@pytest.mark.asyncio
class TestAnalyticsAPI:
    async def test_overview_returns_all_fields(self, async_client: AsyncClient, auth_headers):
        response = await async_client.get("/api/v1/analytics/overview", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        required_fields = [
            "total_leads", "leads_with_email", "emails_sent_total",
            "open_rate_pct", "reply_rate_pct", "meeting_rate_pct",
        ]
        for field in required_fields:
            assert field in data, f"Missing field: {field}"

    async def test_funnel_returns_data_points(self, async_client: AsyncClient, auth_headers):
        response = await async_client.get(
            "/api/v1/analytics/funnel?days=7", headers=auth_headers
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["data"]) == 7
        for point in data["data"]:
            assert "date" in point
            assert "sent" in point

    async def test_health_check(self, async_client: AsyncClient):
        response = await async_client.get("/api/v1/admin/health")
        assert response.status_code == 200
        assert "status" in response.json()

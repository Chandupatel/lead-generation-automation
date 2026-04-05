"""
tests/unit/test_scraper_and_deliverability.py
Unit tests for scraper utilities, proxy manager, and deliverability handlers.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timezone


class TestProxyManager:
    def test_no_proxies_returns_none(self):
        from app.modules.scraper.proxy_manager import ProxyManager
        pm = ProxyManager(proxy_urls=[])
        assert pm.has_proxies is False

    @pytest.mark.asyncio
    async def test_returns_proxy_url(self):
        from app.modules.scraper.proxy_manager import ProxyManager
        pm = ProxyManager(proxy_urls=["http://proxy1:8080"])
        proxy = await pm.get_next_proxy()
        assert proxy == "http://proxy1:8080"

    @pytest.mark.asyncio
    async def test_marks_proxy_failed_and_cools_down(self):
        from app.modules.scraper.proxy_manager import ProxyManager
        pm = ProxyManager(proxy_urls=["http://proxy1:8080"])
        await pm.mark_proxy_failed("http://proxy1:8080")
        # After failure, proxy should be in cooldown
        entry = pm._find("http://proxy1:8080")
        assert entry is not None
        assert not entry.is_available

    @pytest.mark.asyncio
    async def test_marks_proxy_success_restores(self):
        from app.modules.scraper.proxy_manager import ProxyManager
        pm = ProxyManager(proxy_urls=["http://proxy1:8080"])
        await pm.mark_proxy_failed("http://proxy1:8080")
        await pm.mark_proxy_success("http://proxy1:8080")
        entry = pm._find("http://proxy1:8080")
        assert entry.is_available

    @pytest.mark.asyncio
    async def test_all_proxies_failed_returns_none(self):
        from app.modules.scraper.proxy_manager import ProxyManager
        pm = ProxyManager(proxy_urls=["http://proxy1:8080", "http://proxy2:8080"])
        await pm.mark_proxy_failed("http://proxy1:8080")
        await pm.mark_proxy_failed("http://proxy2:8080")
        result = await pm.get_next_proxy()
        assert result is None

    def test_stats_returns_all_proxies(self):
        from app.modules.scraper.proxy_manager import ProxyManager
        pm = ProxyManager(proxy_urls=["http://p1:80", "http://p2:80"])
        stats = pm.stats()
        assert len(stats) == 2
        assert all("url" in s for s in stats)


class TestScraperBase:
    def test_normalize_url_adds_https(self):
        from app.modules.scraper.base import BaseScraper

        class TestScraper(BaseScraper):
            platform_name = "test"
            async def scrape_platform(self, **kw):
                return []

        s = TestScraper()
        assert s.normalize_url("example.com") == "https://example.com"

    def test_normalize_url_strips_trailing_slash(self):
        from app.modules.scraper.base import BaseScraper

        class TestScraper(BaseScraper):
            platform_name = "test"
            async def scrape_platform(self, **kw):
                return []

        s = TestScraper()
        assert s.normalize_url("https://example.com/") == "https://example.com"

    def test_extract_domain(self):
        from app.modules.scraper.base import BaseScraper
        assert BaseScraper.extract_domain("https://www.agency.co.uk/about") == "agency.co.uk"

    def test_scraped_lead_domain_property(self):
        from app.modules.scraper.base import ScrapedLead
        lead = ScrapedLead(
            company_name="Test",
            website_url="https://www.myagency.com",
            country="USA",
            source_platform="yelp",
            source_url="https://yelp.com/biz/test",
        )
        assert lead.website_domain == "myagency.com"


class TestDeliverability:
    @pytest.mark.asyncio
    async def test_add_to_suppression_list(self, db):
        from app.modules.email_agent.deliverability import (
            add_to_suppression_list,
            is_email_suppressed,
        )
        from app.db.models import SuppressionReasonEnum

        await add_to_suppression_list(db, "test@example.com", SuppressionReasonEnum.MANUAL)
        assert await is_email_suppressed(db, "test@example.com") is True

    @pytest.mark.asyncio
    async def test_suppression_is_case_insensitive(self, db):
        from app.modules.email_agent.deliverability import (
            add_to_suppression_list,
            is_email_suppressed,
        )
        from app.db.models import SuppressionReasonEnum

        await add_to_suppression_list(db, "Test@Example.COM", SuppressionReasonEnum.UNSUBSCRIBED)
        assert await is_email_suppressed(db, "test@example.com") is True

    @pytest.mark.asyncio
    async def test_not_suppressed_returns_false(self, db):
        from app.modules.email_agent.deliverability import is_email_suppressed
        result = await is_email_suppressed(db, "notsuppressed@example.com")
        assert result is False

    @pytest.mark.asyncio
    async def test_duplicate_suppression_safe(self, db):
        from app.modules.email_agent.deliverability import add_to_suppression_list
        from app.db.models import SuppressionReasonEnum

        # Adding twice should not raise
        await add_to_suppression_list(db, "dupe@example.com", SuppressionReasonEnum.MANUAL)
        await add_to_suppression_list(db, "dupe@example.com", SuppressionReasonEnum.MANUAL)

    @pytest.mark.asyncio
    async def test_handle_unsubscribe_suppresses_lead(self, db, sample_lead, sample_campaign):
        from app.modules.email_agent.deliverability import handle_unsubscribe, is_email_suppressed

        await handle_unsubscribe(db, sample_lead.primary_email, sample_lead.id)

        # Reload lead from DB
        from sqlalchemy import select
        from app.db.models import Lead
        lead = await db.get(Lead, sample_lead.id)
        assert lead.suppressed is True
        assert await is_email_suppressed(db, sample_lead.primary_email) is True

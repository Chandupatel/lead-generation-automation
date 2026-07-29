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
    """
    Unit tests for deliverability functions using mocked DB.
    Runs without a live PostgreSQL connection.
    """

    def _make_mock_db(self):
        """Return a mock AsyncSession with in-memory suppression tracking."""
        suppressed = set()
        added_objects = []

        db = AsyncMock()
        db._suppressed = suppressed
        db._added = added_objects

        async def scalar_side_effect(stmt):
            stmt_str = str(stmt).lower()
            if "suppression_list" in stmt_str or "suppressionlist" in stmt_str:
                # Extract any email being looked up from the query string
                for email in suppressed:
                    if email in stmt_str:
                        return MagicMock(email=email)
                return None
            return None

        db.scalar = AsyncMock(side_effect=scalar_side_effect)

        def add_side_effect(obj):
            if hasattr(obj, "email") and obj.email:
                suppressed.add(obj.email.lower())
                added_objects.append(obj)
            elif hasattr(obj, "suppressed"):
                pass  # Lead object

        db.add = MagicMock(side_effect=add_side_effect)
        db.flush = AsyncMock()
        db.get = AsyncMock(return_value=None)

        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = []
        db.execute = AsyncMock(return_value=mock_result)

        return db

    @pytest.mark.asyncio
    async def test_add_to_suppression_list(self):
        from app.modules.email_agent.deliverability import add_to_suppression_list
        from app.db.models import SuppressionReasonEnum

        db = self._make_mock_db()
        await add_to_suppression_list(db, "test@example.com", SuppressionReasonEnum.MANUAL)
        assert "test@example.com" in db._suppressed

    @pytest.mark.asyncio
    async def test_suppression_is_case_insensitive(self):
        from app.modules.email_agent.deliverability import add_to_suppression_list
        from app.db.models import SuppressionReasonEnum

        db = self._make_mock_db()
        await add_to_suppression_list(db, "Test@Example.COM", SuppressionReasonEnum.UNSUBSCRIBED)
        assert "test@example.com" in db._suppressed

    @pytest.mark.asyncio
    async def test_not_suppressed_returns_false(self):
        from app.modules.email_agent.deliverability import is_email_suppressed

        db = self._make_mock_db()
        result = await is_email_suppressed(db, "notsuppressed@example.com")
        assert result is False

    @pytest.mark.asyncio
    async def test_duplicate_suppression_safe(self):
        from app.modules.email_agent.deliverability import add_to_suppression_list
        from app.db.models import SuppressionReasonEnum

        db = self._make_mock_db()
        # First add
        await add_to_suppression_list(db, "dupe@example.com", SuppressionReasonEnum.MANUAL)
        # Second add — handle_duplicate should not raise
        try:
            await add_to_suppression_list(db, "dupe@example.com", SuppressionReasonEnum.MANUAL)
        except Exception as exc:
            pytest.fail(f"Duplicate suppression raised: {exc}")
        assert "dupe@example.com" in db._suppressed

    @pytest.mark.asyncio
    async def test_handle_unsubscribe_suppresses_lead(self):
        from app.modules.email_agent.deliverability import handle_unsubscribe
        import uuid

        db = self._make_mock_db()
        lead_id = uuid.uuid4()

        # Patch sheets sync to avoid live Redis dependency in unit tests
        with patch("app.modules.email_agent.deliverability.queue_sheets_sync",
                   new=AsyncMock()):
            await handle_unsubscribe(db, "unsub@example.com", lead_id)

        # handle_unsubscribe uses db.execute(update(Lead)...) rather than
        # mutating an in-memory object, so we verify:
        # 1. The email was added to the in-memory suppression set
        assert "unsub@example.com" in db._suppressed
        # 2. db.execute was called twice (campaign update + lead update)
        assert db.execute.call_count >= 2


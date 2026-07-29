"""
tests/unit/test_new_scrapers.py
Unit tests for Phase 1: robots.txt enforcement (req §5.4) and the
GoodFirms / TopDevelopers scrapers (req §2.2, §2.4).

No live network calls — robots.txt responses are mocked and page parsing runs
against saved HTML fixtures rendered by a real Playwright page where available,
falling back to stubbed element handles otherwise.
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch


# ── Fixtures: saved HTML ──────────────────────────────────────────

GOODFIRMS_HTML = """
<html><body>
  <div class="firm-wrapper">
    <h3 class="entity-title"><a href="/company/acme-software">Acme Software</a></h3>
    <a class="visit-website" href="https://acme-software.com">Visit Website</a>
    <div class="firm-employees">50 - 249</div>
    <div class="firm-pricing hourly-rate">$50 - $99/hr</div>
    <div class="min-project">$10,000+</div>
    <ul class="service-focus"><li>Web Development</li><li>Mobile Apps</li></ul>
    <span class="rating-value">4.8</span>
    <a href="#reviews" class="review-count">32 Reviews</a>
  </div>
  <div class="firm-wrapper">
    <h3 class="entity-title"><a href="/company/no-website-co">No Website Co</a></h3>
    <div class="firm-employees">10 - 49</div>
  </div>
</body></html>
"""

TOPDEVELOPERS_HTML = """
<html><body>
  <div class="company-block">
    <h2><a href="/profile/beta-labs">Beta Labs</a></h2>
    <a class="visit-website" href="https://betalabs.io">Website</a>
    <div class="team-size">10 - 49</div>
    <div class="founded">Founded 2014</div>
    <ul class="expertise"><li>AI/ML</li><li>React</li><li>AI/ML</li></ul>
    <div class="hourly">$25 - $49/hr</div>
  </div>
</body></html>
"""


# ── robots.txt helper (req §5.4) ──────────────────────────────────

class TestCheckRobotsAllowed:
    @pytest.fixture(autouse=True)
    def _clear_cache(self):
        from app.modules.scraper.base import clear_robots_cache
        clear_robots_cache()
        yield
        clear_robots_cache()

    def _mock_response(self, status_code: int, text: str = ""):
        resp = MagicMock()
        resp.status_code = status_code
        resp.text = text
        return resp

    def _patch_get(self, resp=None, side_effect=None):
        client = AsyncMock()
        if side_effect is not None:
            client.get.side_effect = side_effect
        else:
            client.get.return_value = resp
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=client)
        ctx.__aexit__ = AsyncMock(return_value=False)
        return patch("app.modules.scraper.base.httpx.AsyncClient", return_value=ctx)

    @pytest.mark.asyncio
    async def test_allows_path_not_disallowed(self):
        from app.modules.scraper.base import check_robots_allowed
        robots = "User-agent: *\nDisallow: /private/\n"
        with self._patch_get(self._mock_response(200, robots)):
            assert await check_robots_allowed("https://example.com/directory/x") is True

    @pytest.mark.asyncio
    async def test_blocks_disallowed_path(self):
        from app.modules.scraper.base import check_robots_allowed
        robots = "User-agent: *\nDisallow: /directory/\n"
        with self._patch_get(self._mock_response(200, robots)):
            assert await check_robots_allowed("https://example.com/directory/x") is False

    @pytest.mark.asyncio
    async def test_blocks_full_disallow(self):
        from app.modules.scraper.base import check_robots_allowed
        with self._patch_get(self._mock_response(200, "User-agent: *\nDisallow: /\n")):
            assert await check_robots_allowed("https://example.com/anything") is False

    @pytest.mark.asyncio
    async def test_404_robots_means_allow_all(self):
        """RFC 9309: no robots.txt published = no restrictions."""
        from app.modules.scraper.base import check_robots_allowed
        with self._patch_get(self._mock_response(404)):
            assert await check_robots_allowed("https://example.com/x") is True

    @pytest.mark.asyncio
    async def test_500_robots_fails_closed(self):
        """We do not scrape a site whose rules we cannot read."""
        from app.modules.scraper.base import check_robots_allowed
        with self._patch_get(self._mock_response(503)):
            assert await check_robots_allowed("https://example.com/x") is False

    @pytest.mark.asyncio
    async def test_network_error_fails_closed(self):
        from app.modules.scraper.base import check_robots_allowed
        with self._patch_get(side_effect=Exception("connection refused")):
            assert await check_robots_allowed("https://example.com/x") is False

    @pytest.mark.asyncio
    async def test_result_is_cached_per_origin(self):
        from app.modules.scraper.base import check_robots_allowed
        resp = self._mock_response(200, "User-agent: *\nDisallow: /private/\n")
        client = AsyncMock()
        client.get.return_value = resp
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=client)
        ctx.__aexit__ = AsyncMock(return_value=False)
        with patch("app.modules.scraper.base.httpx.AsyncClient", return_value=ctx):
            await check_robots_allowed("https://example.com/a")
            await check_robots_allowed("https://example.com/b")
            await check_robots_allowed("https://example.com/c")
        assert client.get.await_count == 1

    @pytest.mark.asyncio
    async def test_safe_navigate_refuses_disallowed_url(self):
        """Existing scrapers inherit enforcement through safe_navigate."""
        from app.modules.scraper.base import BaseScraper

        class Dummy(BaseScraper):
            platform_name = "dummy"

            async def scrape_platform(self, max_leads, country):
                return []

        page = AsyncMock()
        with self._patch_get(self._mock_response(200, "User-agent: *\nDisallow: /\n")):
            result = await Dummy().safe_navigate(page, "https://example.com/blocked")

        assert result is False
        page.goto.assert_not_called()


# ── ScrapedLead new fields (req §2.9) ─────────────────────────────

class TestScrapedLeadNewFields:
    def test_new_fields_default_safely(self):
        from app.modules.scraper.base import ScrapedLead
        lead = ScrapedLead(
            company_name="Test",
            website_url="https://test.com",
            country="USA",
            source_platform="goodfirms",
            source_url="https://www.goodfirms.co/company/test",
        )
        assert lead.hourly_rate_range is None
        assert lead.min_project_size is None
        assert lead.team_size_range is None
        assert lead.tech_specializations == []

    def test_tech_specializations_not_shared_between_instances(self):
        from app.modules.scraper.base import ScrapedLead
        kwargs = dict(
            company_name="T", website_url="https://t.com", country="USA",
            source_platform="topdevelopers", source_url="https://x",
        )
        a, b = ScrapedLead(**kwargs), ScrapedLead(**kwargs)
        a.tech_specializations.append("React")
        assert b.tech_specializations == []


# ── GoodFirms parsing (req §2.2) ──────────────────────────────────

@pytest.fixture
async def rendered_page():
    """Render fixture HTML in a real Playwright page. Skips if unavailable."""
    try:
        from playwright.async_api import async_playwright
    except ImportError:  # pragma: no cover
        pytest.skip("playwright not installed")

    async def _render(html: str):
        pw = await async_playwright().start()
        try:
            browser = await pw.chromium.launch(headless=True, args=["--no-sandbox"])
        except Exception:  # pragma: no cover - no browser binary in CI
            await pw.stop()
            pytest.skip("playwright chromium binary not installed")
        page = await browser.new_page()
        await page.set_content(html)
        return pw, browser, page

    yield _render


class TestGoodFirmsScraper:
    def test_search_url_for_usa(self):
        from app.modules.scraper.goodfirms import GoodFirmsScraper
        url = GoodFirmsScraper()._build_search_url("USA")
        assert url.endswith("/directory/services/software-development/united-states")

    def test_search_url_falls_back_to_usa(self):
        from app.modules.scraper.goodfirms import GoodFirmsScraper
        s = GoodFirmsScraper()
        assert s._build_search_url("ATLANTIS") == s._build_search_url("USA")

    def test_parse_rating_valid(self):
        from app.modules.scraper.goodfirms import GoodFirmsScraper
        assert GoodFirmsScraper._parse_rating("4.8 out of 5") == 4.8

    def test_parse_rating_rejects_out_of_range(self):
        from app.modules.scraper.goodfirms import GoodFirmsScraper
        assert GoodFirmsScraper._parse_rating("Reviewed 32 times") is None

    def test_parse_rating_handles_none(self):
        from app.modules.scraper.goodfirms import GoodFirmsScraper
        assert GoodFirmsScraper._parse_rating(None) is None

    def test_parse_int_strips_commas(self):
        from app.modules.scraper.goodfirms import GoodFirmsScraper
        assert GoodFirmsScraper._parse_int("1,204 Reviews") == 1204

    def test_parse_int_handles_no_digits(self):
        from app.modules.scraper.goodfirms import GoodFirmsScraper
        assert GoodFirmsScraper._parse_int("No reviews yet") is None

    @pytest.mark.asyncio
    async def test_extracts_lead_from_fixture(self, rendered_page):
        from app.modules.scraper.goodfirms import GoodFirmsScraper
        pw, browser, page = await rendered_page(GOODFIRMS_HTML)
        try:
            leads = await GoodFirmsScraper()._extract_company_list(page, "USA")
        finally:
            await browser.close()
            await pw.stop()

        assert len(leads) == 1  # second card has no website and is skipped
        lead = leads[0]
        assert lead.company_name == "Acme Software"
        assert lead.website_url == "https://acme-software.com"
        assert lead.source_platform == "goodfirms"
        assert lead.hourly_rate_range == "$50 - $99/hr"
        assert lead.min_project_size == "$10,000+"
        assert lead.rating == 4.8
        assert lead.review_count == 32
        assert "Web Development" in lead.services_offered

    @pytest.mark.asyncio
    async def test_returns_empty_on_missing_cards(self, rendered_page):
        from app.modules.scraper.goodfirms import GoodFirmsScraper
        pw, browser, page = await rendered_page("<html><body><p>nothing</p></body></html>")
        try:
            leads = await GoodFirmsScraper()._extract_company_list(page, "USA")
        finally:
            await browser.close()
            await pw.stop()
        assert leads == []


# ── TopDevelopers parsing (req §2.4) ──────────────────────────────

class TestTopDevelopersScraper:
    def test_parse_year(self):
        from app.modules.scraper.topdevelopers import TopDevelopersScraper
        assert TopDevelopersScraper._parse_year("Founded 2014") == 2014

    def test_parse_year_handles_garbage(self):
        from app.modules.scraper.topdevelopers import TopDevelopersScraper
        assert TopDevelopersScraper._parse_year("Established recently") is None
        assert TopDevelopersScraper._parse_year(None) is None

    @pytest.mark.asyncio
    async def test_rate_limit_floor_is_enforced(self):
        """req §2.4 — this platform must never be hit faster than the slow floor."""
        from app.modules.scraper.topdevelopers import TopDevelopersScraper
        s = TopDevelopersScraper()
        with patch("app.modules.scraper.base.asyncio.sleep", new=AsyncMock()) as slept:
            # Caller asks for a fast delay; the override must clamp it up.
            await s.random_delay(0.1, 0.2)
        waited = slept.await_args[0][0]
        assert waited >= s.min_request_delay_s

    @pytest.mark.asyncio
    async def test_extracts_lead_with_tech_tags(self, rendered_page):
        from app.modules.scraper.topdevelopers import TopDevelopersScraper
        pw, browser, page = await rendered_page(TOPDEVELOPERS_HTML)
        try:
            leads = await TopDevelopersScraper()._extract_company_list(page, "USA")
        finally:
            await browser.close()
            await pw.stop()

        assert len(leads) == 1
        lead = leads[0]
        assert lead.company_name == "Beta Labs"
        assert lead.website_url == "https://betalabs.io"
        assert lead.founded_year == 2014
        # Duplicate tags de-duplicated, order preserved
        assert lead.tech_specializations == ["AI/ML", "React"]
        assert lead.hourly_rate_range == "$25 - $49/hr"


# ── Wiring (req §5.1, factory) ────────────────────────────────────

class TestPhase1Wiring:
    def test_new_platforms_in_source_enum(self):
        from app.db.models import SourcePlatformEnum
        assert SourcePlatformEnum("goodfirms")
        assert SourcePlatformEnum("topdevelopers")

    def test_talent_marketplaces_not_yet_added(self):
        """req §2.6-2.8 — pending scope decision, these must stay out."""
        from app.db.models import SourcePlatformEnum
        for value in ("toptal", "arc_dev", "gun_io"):
            with pytest.raises(ValueError):
                SourcePlatformEnum(value)

    def test_factory_resolves_new_scrapers(self):
        from app.workers.tasks.scraping_tasks import _get_scraper
        from app.modules.scraper.goodfirms import GoodFirmsScraper
        from app.modules.scraper.topdevelopers import TopDevelopersScraper
        assert isinstance(_get_scraper("goodfirms"), GoodFirmsScraper)
        assert isinstance(_get_scraper("topdevelopers"), TopDevelopersScraper)

    def test_factory_rejects_unknown_platform(self):
        from app.workers.tasks.scraping_tasks import _get_scraper
        with pytest.raises(ValueError):
            _get_scraper("toptal")

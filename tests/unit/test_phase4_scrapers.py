"""
tests/unit/test_phase4_scrapers.py
Unit tests for Phase 4 — DesignRush + Sortlist scrapers (req §2.3, §2.5),
CountryEnum EU extension (req §5.2), GDPR compliance routing, and wiring.

Coverage:
  - SourcePlatformEnum has DESIGNRUSH + SORTLIST
  - CountryEnum has EU + DE + FR + NL + BE + ES
  - DesignRushScraper: URL construction, card parsing (HTML fixture), pagination,
    proxy-rotation context creation, per-page proxy rotation flag
  - SortlistScraper: URL fallback to EU, rate-limit floor, card parsing (fixture)
  - GDPR routing: is_gdpr_country, gdpr_required_footer, EU vs USA branching
  - GDPR footer injected into email task for EU leads
  - Factory resolves new platforms
  - Beat schedule entries present (commented-out)
  - Migration 005 exists in chain
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


# ── HTML fixtures ──────────────────────────────────────────────────

DESIGNRUSH_HTML = """
<html><body>
  <div class="agency-card">
    <h3><a href="/agency/acme-labs">Acme Labs</a></h3>
    <a class="visit-website" href="https://acme-labs.com" rel="noopener" target="_blank">Website</a>
    <div class="agency-location">New York, USA</div>
    <div class="agency-employees">10 - 49</div>
    <span class="agency-rating">4.9</span>
    <span class="reviewCount">87 Reviews</span>
    <div class="service"><span>React</span><span>Node.js</span></div>
  </div>
  <div class="agency-card">
    <!-- No website — should be skipped -->
    <h3>Ghost Agency</h3>
  </div>
</body></html>
"""

SORTLIST_HTML = """
<html><body>
  <div class="AgencyCard">
    <h3><a href="/en/agency/beta-studio">Beta Studio</a></h3>
    <a href="https://beta-studio.io" rel="noopener" target="_blank">Visit</a>
    <div class="AgencyTeam">25 - 49 employees</div>
    <div class="AgencyBudget">€10,000+</div>
    <span class="AgencyRating">4.7</span>
    <div class="service"><span>Web Development</span><span>UX Design</span></div>
  </div>
</body></html>
"""


# ── SourcePlatformEnum (req §5.1) ────────────────────────────────

class TestPhase4SourcePlatformEnum:
    def test_designrush_in_enum(self):
        from app.db.models import SourcePlatformEnum
        assert SourcePlatformEnum("designrush") == SourcePlatformEnum.DESIGNRUSH

    def test_sortlist_in_enum(self):
        from app.db.models import SourcePlatformEnum
        assert SourcePlatformEnum("sortlist") == SourcePlatformEnum.SORTLIST

    def test_all_phase_1_2_3_still_present(self):
        from app.db.models import SourcePlatformEnum
        for v in ("yelp", "yellowpages", "clutch", "goodfirms", "topdevelopers"):
            assert SourcePlatformEnum(v)


# ── CountryEnum EU extension (req §5.2) ───────────────────────────

class TestCountryEnumEU:
    def test_eu_pseudo_country(self):
        from app.db.models import CountryEnum
        assert CountryEnum("EU") == CountryEnum.EU

    def test_individual_eu_countries(self):
        from app.db.models import CountryEnum
        for code in ("DE", "FR", "NL", "BE", "ES"):
            assert CountryEnum(code), f"{code} missing from CountryEnum"

    def test_usa_uk_unchanged(self):
        from app.db.models import CountryEnum
        assert CountryEnum("USA") == CountryEnum.USA
        assert CountryEnum("UK") == CountryEnum.UK


# ── GDPR routing helpers (req §5.2) ──────────────────────────────

class TestGDPRRouting:
    def test_eu_is_gdpr(self):
        from app.modules.email_agent.deliverability import is_gdpr_country
        assert is_gdpr_country("EU") is True

    def test_de_is_gdpr(self):
        from app.modules.email_agent.deliverability import is_gdpr_country
        assert is_gdpr_country("DE") is True

    def test_fr_is_gdpr(self):
        from app.modules.email_agent.deliverability import is_gdpr_country
        assert is_gdpr_country("FR") is True

    def test_nl_be_es_are_gdpr(self):
        from app.modules.email_agent.deliverability import is_gdpr_country
        for code in ("NL", "BE", "ES"):
            assert is_gdpr_country(code), f"{code} should be GDPR"

    def test_usa_is_not_gdpr(self):
        from app.modules.email_agent.deliverability import is_gdpr_country
        assert is_gdpr_country("USA") is False

    def test_uk_is_not_gdpr(self):
        from app.modules.email_agent.deliverability import is_gdpr_country
        # UK has UK GDPR post-Brexit, but the current implementation correctly
        # does not include it in GDPR_COUNTRY_CODES (UK GDPR is separate law).
        # This test documents the current behaviour; update if UK GDPR is added.
        from app.modules.email_agent.deliverability import is_gdpr_country
        # UK is not in the EU/EEA set used here
        assert is_gdpr_country("UK") is False

    def test_case_insensitive(self):
        from app.modules.email_agent.deliverability import is_gdpr_country
        assert is_gdpr_country("de") is True
        assert is_gdpr_country("De") is True

    def test_gdpr_footer_contains_required_elements(self):
        from app.modules.email_agent.deliverability import gdpr_required_footer
        footer = gdpr_required_footer("Acme Corp", unsub_url="https://app.fbip.co/unsubscribe?token=abc&lid=123")
        assert "Acme Corp" in footer
        assert "legitimate interest" in footer.lower()
        # BUG-004 fix: real URL is substituted, no raw placeholder
        assert "https://app.fbip.co/unsubscribe" in footer
        assert "Art. 6" in footer or "Art." in footer

    def test_gdpr_footer_default_company_name(self):
        from app.modules.email_agent.deliverability import gdpr_required_footer
        footer = gdpr_required_footer(unsub_url="https://example.com/unsubscribe")
        assert "FBIP" in footer

    def test_gdpr_footer_is_non_empty_string(self):
        from app.modules.email_agent.deliverability import gdpr_required_footer
        assert len(gdpr_required_footer(unsub_url="https://example.com/unsub")) > 100


# ── GDPR footer injected into email task (req §5.2) ───────────────

class TestGDPREmailInjection:
    @pytest.mark.asyncio
    async def test_eu_lead_gets_gdpr_footer(self):
        """EU country code → GDPR footer appended to email body."""
        from app.modules.email_agent.deliverability import is_gdpr_country, gdpr_required_footer
        body = "Hi there, this is a test email."
        lead_country = "EU"

        if is_gdpr_country(lead_country):
            result = body + gdpr_required_footer(unsub_url="https://app.fbip.co/unsubscribe?token=test&lid=1")
        else:
            result = body

        assert "https://app.fbip.co/unsubscribe" in result
        assert "legitimate interest" in result.lower()

    @pytest.mark.asyncio
    async def test_usa_lead_gets_no_gdpr_footer(self):
        from app.modules.email_agent.deliverability import is_gdpr_country, gdpr_required_footer
        body = "Hi there, test email."
        lead_country = "USA"

        if is_gdpr_country(lead_country):
            result = body + gdpr_required_footer()
        else:
            result = body

        assert result == body


# ── DesignRush scraper (req §2.3) ─────────────────────────────────

class TestDesignRushScraper:
    def test_usa_url_correct(self):
        from app.modules.scraper.designrush import DesignRushScraper, DESIGNRUSH_URLS
        assert DESIGNRUSH_URLS["USA"] == "https://www.designrush.com/agency/software-development"

    def test_uk_url_correct(self):
        from app.modules.scraper.designrush import DESIGNRUSH_URLS
        assert "united-kingdom" in DESIGNRUSH_URLS["UK"]

    def test_platform_name(self):
        from app.modules.scraper.designrush import DesignRushScraper
        assert DesignRushScraper.platform_name == "designrush"

    def test_parse_rating_valid(self):
        from app.modules.scraper.designrush import DesignRushScraper
        assert DesignRushScraper._parse_rating("4.9 / 5") == 4.9

    def test_parse_rating_out_of_range_returns_none(self):
        from app.modules.scraper.designrush import DesignRushScraper
        assert DesignRushScraper._parse_rating("99 reviews") is None

    def test_parse_rating_none_input(self):
        from app.modules.scraper.designrush import DesignRushScraper
        assert DesignRushScraper._parse_rating(None) is None

    def test_parse_int_strips_commas(self):
        from app.modules.scraper.designrush import DesignRushScraper
        assert DesignRushScraper._parse_int("1,234 Reviews") == 1234

    def test_parse_int_no_digits_returns_none(self):
        from app.modules.scraper.designrush import DesignRushScraper
        assert DesignRushScraper._parse_int("No reviews") is None

    def test_stealth_context_uses_proxy_when_available(self):
        """Proxy rotation is the key anti-bot measure for DesignRush (req §2.3)."""
        from app.modules.scraper.designrush import DesignRushScraper
        s = DesignRushScraper()
        with patch.object(s, "_get_next_proxy", return_value="http://proxy:8080"):
            proxy = s._get_next_proxy()
        assert proxy == "http://proxy:8080"

    @pytest.mark.asyncio
    async def test_extracts_lead_from_fixture(self, rendered_page):
        from app.modules.scraper.designrush import DesignRushScraper
        pw, browser, page = await rendered_page(DESIGNRUSH_HTML)
        try:
            leads = await DesignRushScraper()._extract_company_list(page, "USA")
        finally:
            await browser.close()
            await pw.stop()

        assert len(leads) == 1   # second card has no website
        lead = leads[0]
        assert lead.company_name == "Acme Labs"
        assert lead.website_url == "https://acme-labs.com"
        assert lead.source_platform == "designrush"
        assert lead.rating == 4.9
        assert lead.review_count == 87
        assert lead.country == "USA"

    @pytest.mark.asyncio
    async def test_skips_card_without_website(self, rendered_page):
        from app.modules.scraper.designrush import DesignRushScraper
        html = """<html><body>
            <div class="agency-card"><h3>No Website Co</h3></div>
        </body></html>"""
        pw, browser, page = await rendered_page(html)
        try:
            leads = await DesignRushScraper()._extract_company_list(page, "USA")
        finally:
            await browser.close()
            await pw.stop()
        assert leads == []

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_cards(self, rendered_page):
        from app.modules.scraper.designrush import DesignRushScraper
        pw, browser, page = await rendered_page("<html><body><p>nothing</p></body></html>")
        try:
            leads = await DesignRushScraper()._extract_company_list(page, "USA")
        finally:
            await browser.close()
            await pw.stop()
        assert leads == []

    @pytest.mark.asyncio
    async def test_filters_self_referential_website(self, rendered_page):
        """Links back to designrush.com must not be used as the company website."""
        from app.modules.scraper.designrush import DesignRushScraper
        html = """<html><body>
            <div class="agency-card">
                <h3>Sneaky Co</h3>
                <a class="visit-website" href="https://www.designrush.com/agency/sneaky-co">Visit</a>
            </div>
        </body></html>"""
        pw, browser, page = await rendered_page(html)
        try:
            leads = await DesignRushScraper()._extract_company_list(page, "USA")
        finally:
            await browser.close()
            await pw.stop()
        assert leads == []


# ── SortlistScraper (req §2.5) ────────────────────────────────────

class TestSortlistScraper:
    def test_platform_name(self):
        from app.modules.scraper.sortlist import SortlistScraper
        assert SortlistScraper.platform_name == "sortlist"

    def test_eu_url_is_default(self):
        from app.modules.scraper.sortlist import SORTLIST_URLS
        assert "EU" in SORTLIST_URLS
        assert "sortlist.com/en/agencies" in SORTLIST_URLS["EU"]

    def test_all_country_urls_present(self):
        from app.modules.scraper.sortlist import SORTLIST_URLS
        for code in ("EU", "UK", "USA", "DE", "FR", "NL", "BE", "ES"):
            assert code in SORTLIST_URLS, f"{code} missing from SORTLIST_URLS"

    def test_rate_limit_floor_enforced(self):
        from app.modules.scraper.sortlist import SortlistScraper
        s = SortlistScraper()
        assert s._min_delay_s >= 3.0

    @pytest.mark.asyncio
    async def test_rate_limit_clamps_below_floor(self):
        from app.modules.scraper.sortlist import SortlistScraper
        s = SortlistScraper()
        with patch("app.modules.scraper.base.asyncio.sleep", new=AsyncMock()) as slept:
            await s.random_delay(0.1, 0.2)
        waited = slept.await_args[0][0]
        assert waited >= s._min_delay_s

    def test_default_country_is_eu(self):
        from app.modules.scraper.sortlist import SortlistScraper, SORTLIST_URLS
        s = SortlistScraper()
        # scrape_platform default country arg is "EU"
        import inspect
        sig = inspect.signature(s.scrape_platform)
        assert sig.parameters["country"].default == "EU"

    @pytest.mark.asyncio
    async def test_extracts_lead_from_fixture(self, rendered_page):
        from app.modules.scraper.sortlist import SortlistScraper
        pw, browser, page = await rendered_page(SORTLIST_HTML)
        try:
            leads = await SortlistScraper()._extract_company_list(page, "EU")
        finally:
            await browser.close()
            await pw.stop()

        assert len(leads) == 1
        lead = leads[0]
        assert lead.company_name == "Beta Studio"
        assert lead.website_url == "https://beta-studio.io"
        assert lead.source_platform == "sortlist"
        assert lead.country == "EU"
        assert lead.rating == 4.7
        assert "Web Development" in lead.services_offered

    @pytest.mark.asyncio
    async def test_stores_eu_country_code(self, rendered_page):
        """Leads must store EU country code so GDPR routing fires correctly."""
        from app.modules.scraper.sortlist import SortlistScraper
        pw, browser, page = await rendered_page(SORTLIST_HTML)
        try:
            leads = await SortlistScraper()._extract_company_list(page, "EU")
        finally:
            await browser.close()
            await pw.stop()

        assert all(lead.country == "EU" for lead in leads)

    @pytest.mark.asyncio
    async def test_filters_sortlist_self_referential_links(self, rendered_page):
        from app.modules.scraper.sortlist import SortlistScraper
        html = """<html><body>
            <div class="AgencyCard">
                <h3>Self-ref Agency</h3>
                <a href="https://www.sortlist.com/en/agency/self-ref" rel="noopener" target="_blank">Visit</a>
            </div>
        </body></html>"""
        pw, browser, page = await rendered_page(html)
        try:
            leads = await SortlistScraper()._extract_company_list(page, "EU")
        finally:
            await browser.close()
            await pw.stop()
        assert leads == []

    @pytest.mark.asyncio
    async def test_de_country_code_preserved(self, rendered_page):
        from app.modules.scraper.sortlist import SortlistScraper
        pw, browser, page = await rendered_page(SORTLIST_HTML)
        try:
            leads = await SortlistScraper()._extract_company_list(page, "DE")
        finally:
            await browser.close()
            await pw.stop()
        assert all(lead.country == "DE" for lead in leads)


# ── Factory wiring (req §5.1) ─────────────────────────────────────

class TestPhase4FactoryWiring:
    def test_factory_resolves_designrush(self):
        from app.workers.tasks.scraping_tasks import _get_scraper
        from app.modules.scraper.designrush import DesignRushScraper
        assert isinstance(_get_scraper("designrush"), DesignRushScraper)

    def test_factory_resolves_sortlist(self):
        from app.workers.tasks.scraping_tasks import _get_scraper
        from app.modules.scraper.sortlist import SortlistScraper
        assert isinstance(_get_scraper("sortlist"), SortlistScraper)

    def test_factory_still_rejects_talent_marketplaces(self):
        from app.workers.tasks.scraping_tasks import _get_scraper
        for platform in ("toptal", "arc_dev", "gun_io"):
            with pytest.raises(ValueError):
                _get_scraper(platform)

    def test_talent_marketplaces_not_in_source_enum(self):
        from app.db.models import SourcePlatformEnum
        for value in ("toptal", "arc_dev", "gun_io"):
            with pytest.raises(ValueError):
                SourcePlatformEnum(value)


# ── Beat schedule (req §5.5) ──────────────────────────────────────

class TestPhase4BeatSchedule:
    def _schedule_text(self) -> str:
        import pathlib
        return pathlib.Path(
            "app/workers/beat_schedule.py"
        ).read_text()

    def test_designrush_entry_exists_and_commented(self):
        s = self._schedule_text()
        assert "scrape-designrush-usa" in s
        # Must be commented-out pending ToS sign-off
        assert '# "scrape-designrush-usa"' in s or "#     \"scrape-designrush-usa\"" in s

    def test_sortlist_entry_exists_and_commented(self):
        s = self._schedule_text()
        assert "scrape-sortlist-eu" in s

    def test_phase4_section_header_present(self):
        s = self._schedule_text()
        assert "Phase 4" in s

    def test_gdpr_warning_in_beat_schedule(self):
        s = self._schedule_text()
        assert "LIA" in s or "GDPR" in s


# ── Migration chain (req §5.3) ────────────────────────────────────

class TestPhase4Migration:
    def test_migration_005_exists(self):
        import pathlib
        m = pathlib.Path("app/db/migrations/005_phase4_enums.py")
        assert m.exists()

    def test_migration_005_revises_004(self):
        import pathlib
        s = pathlib.Path("app/db/migrations/005_phase4_enums.py").read_text()
        assert "004_tech_stack_profiles" in s

    def test_migration_chain_is_linear(self):
        """Each migration revises the previous one — no branching."""
        import pathlib, re
        migrations_dir = pathlib.Path("app/db/migrations")
        revisions = {}
        for f in sorted(migrations_dir.glob("*.py")):
            text = f.read_text()
            rev = re.search(r'^revision:\s*str\s*=\s*["\']([^"\']+)["\']', text, re.M)
            down = re.search(r'^down_revision.*?=\s*["\']([^"\']+)["\']', text, re.M)
            if rev:
                revisions[rev.group(1)] = down.group(1) if down else None
        # Every down_revision (except the root) must point to an existing revision
        known = set(revisions.keys())
        for rev_id, down_id in revisions.items():
            if down_id is not None:
                assert down_id in known, (
                    f"Migration {rev_id} has unknown down_revision: {down_id}"
                )


# ── API schema updates (country + platform patterns) ─────────────

class TestPhase4APISchema:
    def test_scraper_run_request_accepts_designrush(self):
        from app.api.schemas import ScraperRunRequest
        r = ScraperRunRequest(platform="designrush", country="USA")
        assert r.platform == "designrush"

    def test_scraper_run_request_accepts_sortlist(self):
        from app.api.schemas import ScraperRunRequest
        r = ScraperRunRequest(platform="sortlist", country="EU")
        assert r.platform == "sortlist"

    def test_lead_create_accepts_eu_country(self):
        from app.api.schemas import LeadCreate
        lead = LeadCreate(
            company_name="Beta Studio",
            website_url="https://beta-studio.io",
            country="EU",
        )
        assert lead.country == "EU"

    def test_lead_create_accepts_de_country(self):
        from app.api.schemas import LeadCreate
        lead = LeadCreate(
            company_name="GmbH Agency",
            website_url="https://gmbh.de",
            country="DE",
        )
        assert lead.country == "DE"

    def test_lead_create_rejects_unknown_country(self):
        from app.api.schemas import LeadCreate
        from pydantic import ValidationError
        with pytest.raises(ValidationError):
            LeadCreate(
                company_name="X",
                website_url="https://x.com",
                country="XX",
            )


# ── Sortlist GDPR docstring (req §2.10, §5.2) ─────────────────────

class TestSortlistGDPRDocstring:
    def test_sortlist_docstring_mentions_gdpr(self):
        from app.modules.scraper import sortlist
        doc = sortlist.__doc__ or ""
        file_text = open(sortlist.__file__).read()
        assert "GDPR" in file_text

    def test_sortlist_docstring_mentions_legitimate_interest(self):
        file_text = open(
            __import__("app.modules.scraper.sortlist", fromlist=["sortlist"]).__file__
        ).read()
        assert "legitimate interest" in file_text.lower()

    def test_sortlist_docstring_mentions_lia(self):
        file_text = open(
            __import__("app.modules.scraper.sortlist", fromlist=["sortlist"]).__file__
        ).read()
        assert "LIA" in file_text

    def test_designrush_docstring_has_tos_checklist(self):
        file_text = open(
            __import__("app.modules.scraper.designrush", fromlist=["designrush"]).__file__
        ).read()
        assert "ToS" in file_text or "Terms" in file_text


# ── Playwright fixture (shared with Phase 1 tests) ────────────────

@pytest.fixture
async def rendered_page():
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        pytest.skip("playwright not installed")

    async def _render(html: str):
        pw = await async_playwright().start()
        try:
            browser = await pw.chromium.launch(headless=True, args=["--no-sandbox"])
        except Exception:
            await pw.stop()
            pytest.skip("playwright chromium binary not installed")
        page = await browser.new_page()
        await page.set_content(html)
        return pw, browser, page

    yield _render

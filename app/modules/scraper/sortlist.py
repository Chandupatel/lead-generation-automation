"""
app/modules/scraper/sortlist.py
Sortlist EU agency marketplace scraper — req §2.5.

── Legal / ToS review (req §2.10) ────────────────────────────────
ToS last reviewed:      NOT YET REVIEWED — see checklist below
Reviewer:               (unassigned)
Scraping prohibited?    UNCONFIRMED — must read Sortlist ToS before enabling.
robots.txt verified?    Enforced at runtime via base.check_robots_allowed().
                        Target path /en/agencies not yet manually confirmed.
Auth required?          No — listing pages are publicly accessible.
Rate limit:             1 request per 3–6s; 45s between result pages.
                        Sortlist is EU-based and more likely to enforce rate
                        limits aggressively than the US directories.
Mitigation:             robots.txt enforced on every navigation; conservative
                        pacing; no login walls bypassed; no CAPTCHA solving.

── GDPR notes (req §5.2) ─────────────────────────────────────────
Sortlist is an EU-based platform.  All lead data collected here may relate
to EU/EEA data subjects, which triggers GDPR obligations even when the
company scraping the data is non-EU (GDPR applies by target geography).

Lawful basis claimed:
  LEGITIMATE INTEREST (Art. 6(1)(f)) — B2B contact data processed for
  outreach to companies that have publicly published their information in a
  business directory for commercial purposes (finding clients).  The data
  subjects (business owners) have a reasonable expectation that their business
  contact details, publicly listed on a commercial platform, may be used for
  B2B outreach.

Required mitigations (must be in place before enabling):
  1. Every outreach email sent to an EU lead MUST include:
     (a) Identity of the data controller (FBIP company name + address)
     (b) Lawful basis disclosure (legitimate interest)
     (c) Unsubscribe / opt-out mechanism (already implemented via campaign
         UNSUBSCRIBED status + suppression list in email_agent/deliverability.py)
  2. Opt-out requests must be honoured within 30 days (Art. 17 / Art. 21).
     The existing GDPR erasure endpoint DELETE /api/v1/leads/{id} satisfies this.
  3. Data minimisation: only business contact data (company name, business
     email, website, public description) is stored — no personal/private data.
  4. Retention: add `sortlist_lead` to any data-retention policy covering GDPR
     leads.  Leads that have opted out must never be re-scraped.
  5. A Legitimate Interests Assessment (LIA) should be documented separately
     and signed off by whoever holds the DPO / legal responsibility role.
     Without a completed LIA, do not process EU lead data at scale.

  ⚠️  DO NOT ENABLE IN THE PRODUCTION BEAT SCHEDULE until:
      (a) §2.10 ToS/robots checklist is signed off by a human reviewer, AND
      (b) The LIA above is completed and filed, AND
      (c) EU email templates include the mandatory GDPR disclosures.
──────────────────────────────────────────────────────────────────
"""
from __future__ import annotations

import asyncio
import re
from typing import List, Optional
from urllib.parse import urljoin

from playwright.async_api import Page, async_playwright

from app.core.config import settings
from app.core.logging import get_logger
from app.core.metrics import leads_scraped_total, scraper_runs_total
from app.modules.scraper.base import BaseScraper, ScrapedLead
from app.modules.scraper.email_extractor import extract_emails_from_website

logger = get_logger(__name__)

# Sortlist supports both EU country-specific and global listing pages.
# "EU" is a meta-country used by this scraper when no specific EU country
# is requested; it maps to the generic English listing.
SORTLIST_URLS = {
    "EU":  "https://www.sortlist.com/en/agencies",
    "UK":  "https://www.sortlist.com/en/agencies/united-kingdom",
    "USA": "https://www.sortlist.com/en/agencies/united-states",
    # Individual EU countries supported for targeted campaigns:
    "DE":  "https://www.sortlist.com/en/agencies/germany",
    "FR":  "https://www.sortlist.com/en/agencies/france",
    "NL":  "https://www.sortlist.com/en/agencies/netherlands",
    "BE":  "https://www.sortlist.com/en/agencies/belgium",
    "ES":  "https://www.sortlist.com/en/agencies/spain",
}

CARD_SELECTOR = (
    'div[class*="AgencyCard"], '
    'div[class*="agency-card"], '
    'li[class*="agency"], '
    'div[class*="agencyItem"]'
)
NAME_SELECTOR = 'h3, h2, [class*="agency-name"], [class*="AgencyName"], [class*="agencyName"]'
WEBSITE_SELECTOR = (
    'a[class*="website"], a[class*="Website"], '
    'a[href*="//"][target="_blank"][rel*="noopener"]'
)
LOCATION_SELECTOR = '[class*="location"], [class*="Location"], [class*="city"]'
TEAM_SIZE_SELECTOR = '[class*="team"], [class*="Team"], [class*="employees"]'
BUDGET_SELECTOR = '[class*="budget"], [class*="Budget"], [class*="minBudget"]'
SPECIALIZATION_SELECTOR = '[class*="service"] span, [class*="specialization"] li, [class*="tag"]'
RATING_SELECTOR = '[class*="rating"], [class*="Rating"], [class*="score"]'
NEXT_PAGE_SELECTOR = 'a[rel="next"], a[aria-label*="next" i], [class*="pagination"] a[class*="next"]'


class SortlistScraper(BaseScraper):
    """
    Sortlist EU agency marketplace scraper.

    Supports EU-wide and per-country scraping.  Defaults to ``EU`` when no
    country override is given and SCRAPER_SORTLIST_COUNTRY is not set.  The
    ``EU`` pseudo-country code is accepted by this scraper and stored on the
    Lead record; the email compliance layer routes it through GDPR logic.
    """
    platform_name = "sortlist"
    base_url = "https://www.sortlist.com"

    # Sortlist is EU-based: enforce a longer minimum delay (req §2.5)
    _min_delay_s: float = 3.0

    async def random_delay(self, min_s: float = 3.0, max_s: float = 6.0) -> None:
        floor = max(min_s, self._min_delay_s)
        await super().random_delay(floor, max(max_s, floor + 2.0))

    async def scrape_platform(
        self, max_leads: int = 50, country: str = "EU"
    ) -> List[ScrapedLead]:
        """
        Scrape Sortlist agency listings.

        ``country`` accepts any key in SORTLIST_URLS (EU, UK, USA, DE, FR, NL,
        BE, ES) or falls back to EU.  This value is stored as-is on the Lead
        record and determines GDPR vs CAN-SPAM email compliance routing.
        """
        leads: List[ScrapedLead] = []
        search_url = SORTLIST_URLS.get(country, SORTLIST_URLS["EU"])

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-blink-features=AutomationControlled",
                ],
            )
            context = await self.create_browser_context(browser)
            page = await context.new_page()

            try:
                page_num = 0
                current_url = search_url

                while len(leads) < max_leads and page_num < settings.SCRAPER_MAX_PAGES:
                    logger.info("sortlist_scraping_page", page=page_num + 1, url=current_url)

                    if not await self.safe_navigate(page, current_url, wait_until="networkidle"):
                        logger.warning("sortlist_navigation_failed", url=current_url)
                        break

                    await self.human_scroll(page)
                    await self.random_delay()

                    companies = await self._extract_company_list(page, country)
                    if not companies:
                        logger.info("sortlist_no_more_results", page=page_num + 1)
                        break

                    for company in companies:
                        if len(leads) >= max_leads:
                            break
                        if not company.website_url:
                            continue
                        email_result = await extract_emails_from_website(
                            company.website_url, company.company_name
                        )
                        if email_result.primary_email:
                            leads.append(company)
                            leads_scraped_total.labels(platform=self.platform_name).inc()
                        await self.random_delay()

                    next_url = await self._get_next_page_url(page, current_url)
                    if not next_url:
                        break
                    current_url = next_url
                    page_num += 1
                    await asyncio.sleep(45)

                scraper_runs_total.labels(platform=self.platform_name, status="success").inc()

            except Exception as e:
                logger.error("sortlist_scraper_error", error=str(e))
                scraper_runs_total.labels(platform=self.platform_name, status="failed").inc()
                raise
            finally:
                await context.close()
                await browser.close()

        return leads

    # ── Extraction ────────────────────────────────────────────────

    async def _extract_company_list(self, page: Page, country: str) -> List[ScrapedLead]:
        companies: List[ScrapedLead] = []
        try:
            await page.wait_for_selector(CARD_SELECTOR, timeout=20000)
            cards = await page.query_selector_all(CARD_SELECTOR)

            for card in cards[:20]:
                try:
                    name = await self._text(card, NAME_SELECTOR)
                    if not name:
                        continue

                    website = await self._href(card, WEBSITE_SELECTOR)
                    if website and "sortlist.com" in website:
                        website = None
                    if not website:
                        continue

                    profile_url = await self._href(card, NAME_SELECTOR)
                    if profile_url:
                        profile_url = urljoin(self.base_url, profile_url)

                    team_size = await self._text(card, TEAM_SIZE_SELECTOR)
                    budget = await self._text(card, BUDGET_SELECTOR)
                    specializations = await self._text_list(card, SPECIALIZATION_SELECTOR)
                    rating_raw = await self._text(card, RATING_SELECTOR)

                    companies.append(
                        ScrapedLead(
                            company_name=name,
                            website_url=self.normalize_url(website),
                            country=country,
                            source_platform=self.platform_name,
                            source_url=profile_url or page.url,
                            employee_count_raw=team_size,
                            services_offered=specializations,
                            tech_specializations=specializations,
                            rating=self._parse_rating(rating_raw),
                            team_size_range=team_size,
                            min_project_size=budget,
                        )
                    )
                except Exception as e:
                    logger.debug("sortlist_card_parse_error", error=str(e))
                    continue

        except Exception as e:
            logger.warning("sortlist_list_extraction_error", error=str(e))

        return companies

    async def _get_next_page_url(self, page: Page, current_url: str) -> Optional[str]:
        try:
            next_btn = await page.query_selector(NEXT_PAGE_SELECTOR)
            if next_btn:
                href = await next_btn.get_attribute("href")
                if href:
                    return urljoin(self.base_url, href)
        except Exception:
            pass
        return None

    # ── DOM helpers ───────────────────────────────────────────────

    @staticmethod
    async def _text(card, selector: str) -> Optional[str]:
        try:
            el = await card.query_selector(selector)
            if el:
                text = (await el.inner_text()).strip()
                return text or None
        except Exception:
            pass
        return None

    @staticmethod
    async def _href(card, selector: str) -> Optional[str]:
        try:
            el = await card.query_selector(selector)
            if el:
                return (await el.get_attribute("href")) or None
        except Exception:
            pass
        return None

    @staticmethod
    async def _text_list(card, selector: str, limit: int = 8) -> List[str]:
        try:
            els = await card.query_selector_all(selector)
            out = []
            for el in els[:limit]:
                text = (await el.inner_text()).strip()
                if text and text not in out:
                    out.append(text)
            return out
        except Exception:
            return []

    @staticmethod
    def _parse_rating(raw: Optional[str]) -> Optional[float]:
        if not raw:
            return None
        m = re.search(r"\d+(?:\.\d+)?", raw)
        if not m:
            return None
        v = float(m.group())
        return v if 0.0 <= v <= 5.0 else None

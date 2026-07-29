"""
app/modules/scraper/goodfirms.py
GoodFirms.co scraper — B2B service-provider directory (Clutch alternative).

── Legal / ToS review (req §2.10) ────────────────────────────────
ToS last reviewed:      NOT YET REVIEWED — see checklist below
Reviewer:               (unassigned)
Scraping prohibited?    UNCONFIRMED
robots.txt verified?    Enforced at runtime via base.check_robots_allowed(),
                        but the target paths have not been manually confirmed.
Auth required?          No — all target pages are public, unauthenticated.
Rate limit:             1 request per 2.5-5.0s to a single domain, plus a
                        30s pause between result pages.
Mitigation:             Conservative pacing; robots.txt enforced on every
                        navigation; no login walls bypassed; no CAPTCHA solving.

  ⚠️  DO NOT ENABLE IN THE PRODUCTION BEAT SCHEDULE until the §2.10 checklist
      is completed and signed off by a human. This module is implementation-
      complete but sign-off-pending. The beat entry is registered commented-out.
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

# Country slug used in the directory URL path.
GOODFIRMS_COUNTRY_SLUGS = {
    "USA": "united-states",
    "UK": "united-kingdom",
}

DEFAULT_CATEGORY = "software-development"

CARD_SELECTOR = (
    'div[class*="firm-wrapper"], li[class*="firm-wrapper"], '
    'div[class*="company-list"] > div[class*="company"]'
)
NAME_SELECTOR = 'h3[class*="entity-title"] a, h3 a, a[class*="visit-profile"]'
WEBSITE_SELECTOR = 'a[class*="visit-website"], a[rel*="nofollow"][target="_blank"]'
EMPLOYEE_SELECTOR = '[class*="employees"], [class*="firm-employees"]'
HOURLY_RATE_SELECTOR = '[class*="hourly-rate"], [class*="firm-pricing"]'
MIN_PROJECT_SELECTOR = '[class*="min-project"], [class*="project-size"]'
SERVICES_SELECTOR = '[class*="service-focus"] li, [class*="firm-service"]'
LOCATION_SELECTOR = '[class*="firm-location"], [class*="location"]'
RATING_SELECTOR = '[class*="rating-value"], [class*="star-rating"]'
REVIEW_COUNT_SELECTOR = '[class*="review-count"], a[href*="#reviews"]'


class GoodFirmsScraper(BaseScraper):
    platform_name = "goodfirms"
    base_url = "https://www.goodfirms.co"

    async def scrape_platform(
        self, max_leads: int = 50, country: str = "USA"
    ) -> List[ScrapedLead]:
        leads: List[ScrapedLead] = []
        search_url = self._build_search_url(country)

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
                while len(leads) < max_leads and page_num < settings.SCRAPER_MAX_PAGES:
                    current_url = (
                        search_url if page_num == 0 else f"{search_url}?page={page_num + 1}"
                    )
                    logger.info("goodfirms_scraping_page", page=page_num + 1, url=current_url)

                    # safe_navigate enforces robots.txt (req §5.4)
                    if not await self.safe_navigate(page, current_url):
                        break

                    await self.human_scroll(page)
                    await self.random_delay(2.5, 5.0)

                    companies = await self._extract_company_list(page, country)
                    if not companies:
                        logger.info("goodfirms_no_more_results", page=page_num + 1)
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
                        await self.random_delay(1.5, 3.5)

                    page_num += 1
                    await asyncio.sleep(30)

                scraper_runs_total.labels(platform=self.platform_name, status="success").inc()

            except Exception as e:
                logger.error("goodfirms_scraper_error", error=str(e))
                scraper_runs_total.labels(platform=self.platform_name, status="failed").inc()
                raise
            finally:
                await context.close()
                await browser.close()

        return leads

    def _build_search_url(self, country: str) -> str:
        slug = GOODFIRMS_COUNTRY_SLUGS.get(country, GOODFIRMS_COUNTRY_SLUGS["USA"])
        return f"{self.base_url}/directory/services/{DEFAULT_CATEGORY}/{slug}"

    # ── Extraction ────────────────────────────────────────────────

    async def _extract_company_list(self, page: Page, country: str) -> List[ScrapedLead]:
        companies: List[ScrapedLead] = []
        try:
            await page.wait_for_selector(CARD_SELECTOR, timeout=15000)
            cards = await page.query_selector_all(CARD_SELECTOR)

            for card in cards[:25]:
                try:
                    name = await self._text(card, NAME_SELECTOR)
                    if not name:
                        continue

                    website = await self._href(card, WEBSITE_SELECTOR)
                    if website and website.startswith(self.base_url):
                        website = None
                    if not website:
                        continue

                    profile_url = await self._href(card, NAME_SELECTOR)
                    if profile_url:
                        profile_url = urljoin(self.base_url, profile_url)

                    employees = await self._text(card, EMPLOYEE_SELECTOR)
                    rating_raw = await self._text(card, RATING_SELECTOR)
                    reviews_raw = await self._text(card, REVIEW_COUNT_SELECTOR)

                    companies.append(
                        ScrapedLead(
                            company_name=name,
                            website_url=self.normalize_url(website),
                            country=country,
                            source_platform=self.platform_name,
                            source_url=profile_url or page.url,
                            employee_count_raw=employees,
                            services_offered=await self._text_list(card, SERVICES_SELECTOR),
                            rating=self._parse_rating(rating_raw),
                            review_count=self._parse_int(reviews_raw),
                            hourly_rate_range=await self._text(card, HOURLY_RATE_SELECTOR),
                            min_project_size=await self._text(card, MIN_PROJECT_SELECTOR),
                            team_size_range=employees,
                        )
                    )
                except Exception as e:
                    logger.debug("goodfirms_card_parse_error", error=str(e))
                    continue

        except Exception as e:
            logger.warning("goodfirms_list_extraction_error", error=str(e))

        return companies

    # ── Small DOM helpers ─────────────────────────────────────────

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
                href = await el.get_attribute("href")
                return href or None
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
                if text:
                    out.append(text)
            return out
        except Exception:
            return []

    @staticmethod
    def _parse_rating(raw: Optional[str]) -> Optional[float]:
        if not raw:
            return None
        match = re.search(r"\d+(?:\.\d+)?", raw)
        if not match:
            return None
        value = float(match.group())
        return value if 0.0 <= value <= 5.0 else None

    @staticmethod
    def _parse_int(raw: Optional[str]) -> Optional[int]:
        if not raw:
            return None
        match = re.search(r"\d[\d,]*", raw)
        if not match:
            return None
        return int(match.group().replace(",", ""))

"""
app/modules/scraper/topdevelopers.py
TopDevelopers.co scraper — software-development-specific directory.

Highest-relevance source per req §2.4: companies here carry explicit tech
specialization tags, which feed both the §3 quality score and §4 tech stack work.

── Legal / ToS review (req §2.10) ────────────────────────────────
ToS last reviewed:      NOT YET REVIEWED — see checklist below
Reviewer:               (unassigned)
Scraping prohibited?    UNCONFIRMED
robots.txt verified?    Enforced at runtime via base.check_robots_allowed(),
                        target paths not yet manually confirmed.
Auth required?          No — all target pages are public, unauthenticated.
Rate limit:             DELIBERATELY SLOWER THAN THE OTHER SCRAPERS.
                        Minimum 5s between requests (req §2.4 notes this is a
                        smaller site with lower rate-limit tolerance), 45s
                        between result pages, max 15 cards per page.
Mitigation:             Conservative pacing; robots.txt enforced on every
                        navigation; no login walls bypassed; no CAPTCHA solving.

  ⚠️  DO NOT ENABLE IN THE PRODUCTION BEAT SCHEDULE until the §2.10 checklist
      is completed and signed off by a human.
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

TOPDEVELOPERS_URLS = {
    "USA": "https://www.topdevelopers.co/directory/software-development-companies/united-states",
    "UK": "https://www.topdevelopers.co/directory/software-development-companies/united-kingdom",
}

CARD_SELECTOR = 'div[class*="company-block"], div[class*="listing-item"], li[class*="company"]'
NAME_SELECTOR = 'h2 a, h3 a, a[class*="company-name"]'
WEBSITE_SELECTOR = 'a[class*="visit-website"], a[class*="website"], a[title*="Website"]'
LOCATION_SELECTOR = '[class*="location"], [class*="address"]'
EMPLOYEE_SELECTOR = '[class*="employee"], [class*="team-size"]'
FOUNDED_SELECTOR = '[class*="founded"], [class*="established"]'
TECH_TAG_SELECTOR = '[class*="skill"] li, [class*="focus-area"] li, [class*="tech-tag"], [class*="expertise"] li'
HOURLY_RATE_SELECTOR = '[class*="hourly"], [class*="rate"]'
MIN_PROJECT_SELECTOR = '[class*="min-project"], [class*="budget"]'


class TopDevelopersScraper(BaseScraper):
    platform_name = "topdevelopers"
    base_url = "https://www.topdevelopers.co"

    #: Smaller site — never go faster than this between requests (req §2.4).
    min_request_delay_s: float = settings.SCRAPER_SLOW_DOMAIN_MIN_DELAY_S

    async def random_delay(self, min_s: float = 5.0, max_s: float = 8.0) -> None:
        """Override: clamp the floor up to this platform's slower rate limit."""
        floor = max(min_s, self.min_request_delay_s)
        await super().random_delay(floor, max(max_s, floor + 2.0))

    async def scrape_platform(
        self, max_leads: int = 50, country: str = "USA"
    ) -> List[ScrapedLead]:
        leads: List[ScrapedLead] = []
        search_url = TOPDEVELOPERS_URLS.get(country, TOPDEVELOPERS_URLS["USA"])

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
                    logger.info("topdevelopers_scraping_page", page=page_num + 1)

                    if not await self.safe_navigate(page, current_url):
                        break

                    await self.human_scroll(page)
                    await self.random_delay()

                    companies = await self._extract_company_list(page, country)
                    if not companies:
                        logger.info("topdevelopers_no_more_results", page=page_num + 1)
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

                    page_num += 1
                    # Longer inter-page pause than the other directories.
                    await asyncio.sleep(45)

                scraper_runs_total.labels(platform=self.platform_name, status="success").inc()

            except Exception as e:
                logger.error("topdevelopers_scraper_error", error=str(e))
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
            await page.wait_for_selector(CARD_SELECTOR, timeout=15000)
            cards = await page.query_selector_all(CARD_SELECTOR)

            # Cap lower than other scrapers — smaller site, gentler footprint.
            for card in cards[:15]:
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
                    tech_tags = await self._text_list(card, TECH_TAG_SELECTOR)

                    companies.append(
                        ScrapedLead(
                            company_name=name,
                            website_url=self.normalize_url(website),
                            country=country,
                            source_platform=self.platform_name,
                            source_url=profile_url or page.url,
                            employee_count_raw=employees,
                            founded_year=self._parse_year(
                                await self._text(card, FOUNDED_SELECTOR)
                            ),
                            services_offered=tech_tags,
                            tech_specializations=tech_tags,
                            team_size_range=employees,
                            hourly_rate_range=await self._text(card, HOURLY_RATE_SELECTOR),
                            min_project_size=await self._text(card, MIN_PROJECT_SELECTOR),
                        )
                    )
                except Exception as e:
                    logger.debug("topdevelopers_card_parse_error", error=str(e))
                    continue

        except Exception as e:
            logger.warning("topdevelopers_list_extraction_error", error=str(e))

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
    async def _text_list(card, selector: str, limit: int = 10) -> List[str]:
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
    def _parse_year(raw: Optional[str]) -> Optional[int]:
        if not raw:
            return None
        match = re.search(r"(19|20)\d{2}", raw)
        return int(match.group()) if match else None

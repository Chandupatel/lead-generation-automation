"""
app/modules/scraper/designrush.py
DesignRush agency directory scraper — req §2.3.

── Legal / ToS review (req §2.10) ────────────────────────────────
ToS last reviewed:      NOT YET REVIEWED — see checklist below
Reviewer:               (unassigned)
Scraping prohibited?    UNCONFIRMED — DesignRush has been reported to use
                        Cloudflare-style protection and actively monitors for
                        scrapers; treat as Medium risk until manual ToS review
                        is complete.
robots.txt verified?    Enforced at runtime via base.check_robots_allowed().
                        Target path /agency/software-development not yet
                        manually confirmed allowed.
Auth required?          No — target pages are public listing pages.
Rate limit:             1 request per 3–6s (slower than default due to
                        Cloudflare-style challenge risk); 45s between pages.
Mitigation:             Stealth context (no-automation flags), proxy rotation
                        on every navigation (req §2.3 medium anti-bot note),
                        robots.txt enforced, no CAPTCHA solving.

  ⚠️  DO NOT ENABLE IN THE PRODUCTION BEAT SCHEDULE until the §2.10 checklist
      is completed and signed off by a human.  Also strongly recommended:
      run a manual 5-lead test with `max_leads=5` in staging with a dedicated
      proxy IP before enabling the full run.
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

DESIGNRUSH_URLS = {
    "USA": "https://www.designrush.com/agency/software-development",
    "UK": "https://www.designrush.com/agency/software-development/united-kingdom",
}

# DesignRush uses Next.js SSR — most data is in the rendered HTML.
# These selectors target the standard listing page card structure.
CARD_SELECTOR = (
    'div[class*="agency-card"], '
    'div[class*="profile-card"], '
    'article[class*="agency"], '
    'div[class*="agencyCard"]'
)
NAME_SELECTOR = 'h3, h2, [class*="agency-name"], [class*="agencyName"]'
WEBSITE_SELECTOR = 'a[class*="visit-website"], a[class*="visitWebsite"], a[href*="//"][rel*="noopener"]'
LOCATION_SELECTOR = '[class*="location"], [class*="agency-location"], [class*="agencyLocation"]'
EMPLOYEE_SELECTOR = '[class*="employee"], [class*="team-size"], [class*="teamSize"]'
RATING_SELECTOR = '[class*="rating"], [class*="score"], [class*="stars"]'
REVIEW_COUNT_SELECTOR = '[class*="review-count"], [class*="reviewCount"], [class*="reviews"]'
SERVICES_SELECTOR = '[class*="service"], [class*="specialization"], [class*="expertise"] span'
PORTFOLIO_SELECTOR = 'a[class*="portfolio"], a[href*="/agency/"][class*="profile"]'
DESCRIPTION_SELECTOR = 'p[class*="description"], [class*="tagline"], [class*="overview"]'
NEXT_PAGE_SELECTOR = 'a[rel="next"], a[aria-label*="next" i], button[aria-label*="next" i]'


class DesignRushScraper(BaseScraper):
    platform_name = "designrush"
    base_url = "https://www.designrush.com"

    async def scrape_platform(
        self, max_leads: int = 50, country: str = "USA"
    ) -> List[ScrapedLead]:
        leads: List[ScrapedLead] = []
        search_url = DESIGNRUSH_URLS.get(country, DESIGNRUSH_URLS["USA"])

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-blink-features=AutomationControlled",
                    # Extra stealth flags for Cloudflare-class protection (req §2.3)
                    "--disable-web-security",
                    "--disable-features=IsolateOrigins,site-per-process",
                ],
            )
            # Rotate proxy on every browser context for this platform (req §2.3)
            context = await self._create_stealth_context(browser)
            page = await context.new_page()

            try:
                page_num = 0
                current_url = search_url

                while len(leads) < max_leads and page_num < settings.SCRAPER_MAX_PAGES:
                    logger.info("designrush_scraping_page", page=page_num + 1, url=current_url)

                    # Rotate proxy context on each page (medium anti-bot difficulty)
                    if page_num > 0:
                        await context.close()
                        context = await self._create_stealth_context(browser)
                        page = await context.new_page()

                    # safe_navigate enforces robots.txt
                    if not await self.safe_navigate(page, current_url, wait_until="networkidle"):
                        logger.warning("designrush_navigation_failed", url=current_url)
                        break

                    await self.human_scroll(page)
                    await self.random_delay(3.0, 6.0)

                    companies = await self._extract_company_list(page, country)
                    if not companies:
                        logger.info("designrush_no_more_results", page=page_num + 1)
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
                        await self.random_delay(2.0, 4.0)

                    next_url = await self._get_next_page_url(page, current_url)
                    if not next_url:
                        break
                    current_url = next_url
                    page_num += 1
                    await asyncio.sleep(45)

                scraper_runs_total.labels(platform=self.platform_name, status="success").inc()

            except Exception as e:
                logger.error("designrush_scraper_error", error=str(e))
                scraper_runs_total.labels(platform=self.platform_name, status="failed").inc()
                raise
            finally:
                await context.close()
                await browser.close()

        return leads

    async def _create_stealth_context(self, browser):
        """
        Create a browser context with a rotated proxy and stealth UA.

        DesignRush uses Cloudflare-style fingerprinting (req §2.3).  We rotate
        the proxy on every page rather than just per-run, and use the most
        realistic UA possible.  `create_browser_context` already handles UA
        and extra stealth headers — we override proxy here.
        """
        proxy = self._get_next_proxy()
        if proxy:
            return await browser.new_context(
                proxy={"server": proxy},
                viewport={"width": 1920, "height": 1080},
                user_agent=self._random_ua(),
                locale="en-US",
                timezone_id="America/New_York",
                java_script_enabled=True,
                extra_http_headers={
                    "Accept-Language": "en-US,en;q=0.9",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Sec-Fetch-Mode": "navigate",
                    "Sec-Fetch-Site": "none",
                },
            )
        return await self.create_browser_context(browser)

    def _random_ua(self) -> str:
        try:
            from fake_useragent import UserAgent
            ua = UserAgent()
            return ua.chrome
        except Exception:
            return (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )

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
                    if website and (
                        self.base_url in website
                        or "designrush.com" in website
                    ):
                        website = None

                    # Fall back to profile page URL (captured separately)
                    profile_url = await self._href(card, PORTFOLIO_SELECTOR)
                    if profile_url:
                        profile_url = urljoin(self.base_url, profile_url)

                    if not website:
                        continue

                    location = await self._text(card, LOCATION_SELECTOR)
                    employees = await self._text(card, EMPLOYEE_SELECTOR)
                    rating_raw = await self._text(card, RATING_SELECTOR)
                    reviews_raw = await self._text(card, REVIEW_COUNT_SELECTOR)
                    services = await self._text_list(card, SERVICES_SELECTOR)
                    description = await self._text(card, DESCRIPTION_SELECTOR)

                    companies.append(
                        ScrapedLead(
                            company_name=name,
                            website_url=self.normalize_url(website),
                            country=country,
                            source_platform=self.platform_name,
                            source_url=profile_url or page.url,
                            employee_count_raw=employees,
                            services_offered=services,
                            rating=self._parse_rating(rating_raw),
                            review_count=self._parse_int(reviews_raw),
                            team_size_range=employees,
                        )
                    )
                except Exception as e:
                    logger.debug("designrush_card_parse_error", error=str(e))
                    continue

        except Exception as e:
            logger.warning("designrush_list_extraction_error", error=str(e))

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

    @staticmethod
    def _parse_int(raw: Optional[str]) -> Optional[int]:
        if not raw:
            return None
        m = re.search(r"\d[\d,]*", raw)
        return int(m.group().replace(",", "")) if m else None

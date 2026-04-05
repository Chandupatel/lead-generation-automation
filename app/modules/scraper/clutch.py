"""
app/modules/scraper/clutch.py
Clutch.io scraper for digital marketing agencies.
Clutch is the most structured source — includes employee count, services, reviews.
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

CLUTCH_URLS = {
    "USA": "https://clutch.co/agencies/digital-marketing/us",
    "UK": "https://clutch.co/agencies/digital-marketing/united-kingdom",
}

COMPANY_CARD_SELECTOR = 'li[class*="provider-list-item"], div[class*="provider"]'
COMPANY_NAME_SELECTOR = 'h3[class*="company-name"], a[class*="company-name"]'
WEBSITE_SELECTOR = 'a[class*="website"], a[title="Visit Website"]'
EMPLOYEE_SELECTOR = '[class*="employee"], [data-label="Employees"]'
SERVICES_SELECTOR = '[class*="service-focus"], [class*="services"]'
NEXT_PAGE_SELECTOR = 'a[rel="next"], a[aria-label="Next page"]'


class ClutchScraper(BaseScraper):
    platform_name = "clutch"
    base_url = "https://clutch.co"

    async def scrape_platform(self, max_leads: int = 50, country: str = "USA") -> List[ScrapedLead]:
        leads: List[ScrapedLead] = []
        search_url = CLUTCH_URLS.get(country, CLUTCH_URLS["USA"])

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-setuid-sandbox",
                      "--disable-blink-features=AutomationControlled"],
            )
            context = await self.create_browser_context(browser)
            page = await context.new_page()

            try:
                page_num = 0
                current_url = search_url

                while len(leads) < max_leads and page_num < settings.SCRAPER_MAX_PAGES:
                    logger.info("clutch_scraping_page", page=page_num + 1)
                    success = await self.safe_navigate(page, current_url)
                    if not success:
                        break

                    await self.human_scroll(page)
                    await self.random_delay(2.5, 5.0)

                    companies = await self._extract_company_list(page, country)
                    if not companies:
                        logger.info("clutch_no_more_results", page=page_num)
                        break

                    for company in companies:
                        if len(leads) >= max_leads:
                            break
                        if company.website_url:
                            email_result = await extract_emails_from_website(
                                company.website_url, company.company_name
                            )
                            if email_result.primary_email:
                                leads.append(company)
                                leads_scraped_total.labels(platform="clutch").inc()
                        await self.random_delay(1.5, 3.5)

                    next_url = await self._get_next_page_url(page, current_url)
                    if not next_url:
                        break
                    current_url = next_url
                    page_num += 1
                    await asyncio.sleep(30)

                scraper_runs_total.labels(platform="clutch", status="success").inc()

            except Exception as e:
                logger.error("clutch_scraper_error", error=str(e))
                scraper_runs_total.labels(platform="clutch", status="failed").inc()
                raise
            finally:
                await context.close()
                await browser.close()

        return leads

    async def _extract_company_list(self, page: Page, country: str) -> List[ScrapedLead]:
        companies = []
        try:
            await page.wait_for_selector(COMPANY_CARD_SELECTOR, timeout=15000)
            cards = await page.query_selector_all(COMPANY_CARD_SELECTOR)

            for card in cards[:20]:
                try:
                    # Company name
                    name_el = await card.query_selector(COMPANY_NAME_SELECTOR)
                    if not name_el:
                        continue
                    name = (await name_el.inner_text()).strip()
                    if not name:
                        continue

                    # Profile URL
                    profile_url = await self._get_profile_url(card)

                    # Website
                    website = await self._get_website(card)
                    if not website:
                        # Try visiting profile page
                        if profile_url:
                            website = await self._get_website_from_profile(page, profile_url)
                    if not website:
                        continue

                    # Employee count
                    employee_count = await self._get_employee_count(card)

                    # Filter large agencies
                    if employee_count and self._parse_employee_max(employee_count) > 50:
                        continue

                    # Services
                    services = await self._get_services(card)

                    companies.append(ScrapedLead(
                        company_name=name,
                        website_url=self.normalize_url(website),
                        country=country,
                        source_platform=self.platform_name,
                        source_url=profile_url or page.url,
                        employee_count_raw=employee_count,
                        services_offered=services,
                    ))
                except Exception as e:
                    logger.debug("clutch_card_parse_error", error=str(e))
                    continue

        except Exception as e:
            logger.warning("clutch_list_extraction_error", error=str(e))

        return companies

    async def _get_profile_url(self, card) -> Optional[str]:
        try:
            a = await card.query_selector("h3 a, a[class*='company-name']")
            if a:
                href = await a.get_attribute("href")
                if href:
                    return urljoin(self.base_url, href)
        except Exception:
            pass
        return None

    async def _get_website(self, card) -> Optional[str]:
        try:
            a = await card.query_selector(WEBSITE_SELECTOR)
            if a:
                href = await a.get_attribute("href")
                if href and not href.startswith(self.base_url):
                    return href
        except Exception:
            pass
        return None

    async def _get_website_from_profile(self, page: Page, profile_url: str) -> Optional[str]:
        """Navigate to Clutch profile page and extract website URL."""
        profile_page = await page.context.new_page()
        try:
            await self.safe_navigate(profile_page, profile_url)
            await self.random_delay(1.0, 2.0)
            a = await profile_page.query_selector('a[title="Visit Website"], a[class*="website"]')
            if a:
                href = await a.get_attribute("href")
                if href:
                    return href
        except Exception:
            pass
        finally:
            await profile_page.close()
        return None

    async def _get_employee_count(self, card) -> Optional[str]:
        try:
            el = await card.query_selector(EMPLOYEE_SELECTOR)
            if el:
                return (await el.inner_text()).strip()
        except Exception:
            pass
        return None

    async def _get_services(self, card) -> List[str]:
        try:
            els = await card.query_selector_all(SERVICES_SELECTOR)
            services = []
            for el in els[:5]:
                text = (await el.inner_text()).strip()
                if text:
                    services.append(text)
            return services
        except Exception:
            return []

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

    @staticmethod
    def _parse_employee_max(employee_str: str) -> int:
        """Parse '10-49 employees' → return max value."""
        numbers = re.findall(r"\d+", employee_str.replace(",", ""))
        if numbers:
            return max(int(n) for n in numbers)
        return 0

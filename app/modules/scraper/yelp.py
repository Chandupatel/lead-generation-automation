"""
app/modules/scraper/yelp.py
Yelp scraper for digital marketing agencies in USA/UK.
Uses Playwright for dynamic content loading with full anti-detection.
"""
from __future__ import annotations

import asyncio
import re
from typing import List, Optional
from urllib.parse import quote_plus

from playwright.async_api import Page, async_playwright

from app.core.config import settings
from app.core.logging import get_logger
from app.core.metrics import leads_scraped_total, scraper_runs_total
from app.modules.scraper.base import BaseScraper, ScrapedLead
from app.modules.scraper.email_extractor import extract_emails_from_website

logger = get_logger(__name__)

YELP_SEARCH_URLS = {
    "USA": "https://www.yelp.com/search?find_desc=digital+marketing+agency&find_loc=United+States",
    "UK": "https://www.yelp.co.uk/search?find_desc=digital+marketing+agency&find_loc=United+Kingdom",
}

# Selectors (as of 2024 — may need updating)
LISTING_CARD_SELECTOR = '[class*="businessName"]'
RESULT_CONTAINER = '[data-testid="serp-ia-card"]'
NEXT_PAGE_SELECTOR = 'a[aria-label="Next"]'
BUSINESS_URL_SELECTOR = 'a[href*="/biz/"]'
PHONE_SELECTOR = 'p[class*="phoneNumber"]'
WEBSITE_LINK_SELECTOR = 'a[href*="biz_redir"]'


class YelpScraper(BaseScraper):
    platform_name = "yelp"
    base_url = "https://www.yelp.com"

    async def scrape_platform(self, max_leads: int = 50, country: str = "USA") -> List[ScrapedLead]:
        leads: List[ScrapedLead] = []
        search_url = YELP_SEARCH_URLS.get(country, YELP_SEARCH_URLS["USA"])

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                ],
            )
            context = await self.create_browser_context(browser)
            page = await context.new_page()

            try:
                page_num = 0
                current_url = search_url

                while len(leads) < max_leads and page_num < settings.SCRAPER_MAX_PAGES:
                    logger.info("yelp_scraping_page", page=page_num + 1, url=current_url)

                    success = await self.safe_navigate(page, current_url)
                    if not success:
                        logger.warning("yelp_page_load_failed", page=page_num)
                        break

                    await self.human_scroll(page)
                    await self.random_delay(2.0, 4.0)

                    # Extract business links from listing page
                    biz_links = await self._extract_business_links(page)
                    if not biz_links:
                        logger.info("yelp_no_more_results", page=page_num)
                        break

                    logger.info("yelp_found_links", count=len(biz_links), page=page_num + 1)

                    for biz_url in biz_links:
                        if len(leads) >= max_leads:
                            break
                        lead = await self._scrape_business_page(context, biz_url, country)
                        if lead:
                            leads.append(lead)
                            leads_scraped_total.labels(platform="yelp").inc()
                            await self.random_delay(2.0, 5.0)

                    # Check for next page
                    next_url = await self._get_next_page_url(page)
                    if not next_url:
                        break
                    current_url = next_url
                    page_num += 1
                    await asyncio.sleep(30)  # Back off between pages

                scraper_runs_total.labels(platform="yelp", status="success").inc()

            except Exception as e:
                logger.error("yelp_scraper_error", error=str(e))
                scraper_runs_total.labels(platform="yelp", status="failed").inc()
                raise
            finally:
                await context.close()
                await browser.close()

        return leads

    async def _extract_business_links(self, page: Page) -> List[str]:
        """Extract business detail page URLs from the search results page."""
        links = []
        try:
            await page.wait_for_selector(BUSINESS_URL_SELECTOR, timeout=10000)
            anchors = await page.query_selector_all(BUSINESS_URL_SELECTOR)
            for a in anchors:
                href = await a.get_attribute("href")
                if href and "/biz/" in href:
                    full_url = href if href.startswith("http") else f"https://www.yelp.com{href}"
                    # Remove query params from biz URLs
                    full_url = full_url.split("?")[0]
                    if full_url not in links:
                        links.append(full_url)
        except Exception as e:
            logger.debug("yelp_link_extraction_error", error=str(e))
        return links[:20]  # Max 20 per page

    async def _scrape_business_page(
        self, context, biz_url: str, country: str
    ) -> Optional[ScrapedLead]:
        """Scrape individual Yelp business page."""
        page = await context.new_page()
        try:
            success = await self.safe_navigate(page, biz_url, wait_until="domcontentloaded")
            if not success:
                return None

            await self.human_scroll(page)

            # Company name
            company_name = await self._safe_text(
                page, 'h1[class*="businessName"], h1[itemprop="name"], h1'
            )
            if not company_name:
                return None

            # Phone
            phone = await self._safe_text(page, 'p[class*="phoneNumber"], [class*="phone"]')

            # External website
            website_url = await self._extract_website_url(page)
            if not website_url:
                logger.debug("yelp_no_website", company=company_name)
                return None

            website_url = self.normalize_url(website_url)

            # Rating and review count
            rating = await self._extract_rating(page)
            review_count = await self._extract_review_count(page)

            # Skip large businesses (>50 reviews as proxy for size)
            if review_count and review_count > 200:
                logger.debug("yelp_skip_large", company=company_name, reviews=review_count)
                return None

            # Extract emails from the actual website
            email_result = await extract_emails_from_website(website_url, company_name)

            lead = ScrapedLead(
                company_name=company_name.strip(),
                website_url=website_url,
                country=country,
                source_platform=self.platform_name,
                source_url=biz_url,
                phone=phone,
                rating=rating,
                review_count=review_count,
            )

            logger.info(
                "yelp_lead_scraped",
                company=company_name,
                has_email=email_result.primary_email is not None,
            )
            return lead

        except Exception as e:
            logger.debug("yelp_biz_scrape_error", url=biz_url, error=str(e))
            return None
        finally:
            await page.close()

    async def _extract_website_url(self, page: Page) -> Optional[str]:
        """Extract the external website URL from Yelp's redirect link."""
        try:
            # Yelp wraps external links in /biz_redir
            link_el = await page.query_selector('a[href*="biz_redir"]')
            if link_el:
                href = await link_el.get_attribute("href")
                if href:
                    # Extract the actual URL from Yelp's redirect
                    match = re.search(r"url=([^&]+)", href)
                    if match:
                        from urllib.parse import unquote
                        return unquote(match.group(1))
            # Fallback: look for external links directly
            els = await page.query_selector_all('a[target="_blank"][rel*="noopener"]')
            for el in els:
                href = await el.get_attribute("href")
                if href and href.startswith("http") and "yelp.com" not in href:
                    return href
        except Exception:
            pass
        return None

    async def _extract_rating(self, page: Page) -> Optional[float]:
        try:
            text = await self._safe_text(page, '[aria-label*="star rating"]')
            if text:
                match = re.search(r"(\d+\.?\d*)", text)
                if match:
                    return float(match.group(1))
        except Exception:
            pass
        return None

    async def _extract_review_count(self, page: Page) -> Optional[int]:
        try:
            text = await self._safe_text(page, '[class*="reviewCount"], [class*="review-count"]')
            if text:
                match = re.search(r"(\d+)", text.replace(",", ""))
                if match:
                    return int(match.group(1))
        except Exception:
            pass
        return None

    async def _get_next_page_url(self, page: Page) -> Optional[str]:
        try:
            next_btn = await page.query_selector(NEXT_PAGE_SELECTOR)
            if next_btn:
                href = await next_btn.get_attribute("href")
                if href:
                    return href if href.startswith("http") else f"https://www.yelp.com{href}"
        except Exception:
            pass
        return None

    async def _safe_text(self, page: Page, selector: str) -> Optional[str]:
        try:
            el = await page.query_selector(selector)
            if el:
                return (await el.inner_text()).strip()
        except Exception:
            pass
        return None

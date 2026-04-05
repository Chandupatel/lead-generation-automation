"""
app/modules/scraper/yellowpages.py
YellowPages scraper — uses httpx + BeautifulSoup (semi-static pages).
Falls back to Playwright for dynamic content.
"""
from __future__ import annotations

import asyncio
import re
from typing import List, Optional
from urllib.parse import urljoin, urlencode

import httpx
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

from app.core.config import settings
from app.core.logging import get_logger
from app.core.metrics import leads_scraped_total, scraper_runs_total
from app.modules.scraper.base import BaseScraper, ScrapedLead
from app.modules.scraper.email_extractor import extract_emails_from_website

logger = get_logger(__name__)

YP_SEARCH_URLS = {
    "USA": "https://www.yellowpages.com/search?search_terms=digital+marketing+agency&geo_location_terms=United+States",
    "UK": "https://www.yell.com/s/digital+marketing+agency-united+kingdom.html",
}

# YP selectors
YP_RESULT_CARD = "div.result, .search-results .v-card"
YP_COMPANY_NAME = "a.business-name span, h2.n a"
YP_PHONE = "div.phones.phone.primary"
YP_WEBSITE = "a.track-visit-website"
YP_CATEGORY = "div.categories a"
YP_NEXT_PAGE = "a.next.ajax-page"


class YellowPagesScraper(BaseScraper):
    platform_name = "yellowpages"
    base_url = "https://www.yellowpages.com"

    def __init__(self):
        super().__init__()
        self._http_client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=20.0,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )

    async def scrape_platform(self, max_leads: int = 50, country: str = "USA") -> List[ScrapedLead]:
        leads: List[ScrapedLead] = []
        search_url = YP_SEARCH_URLS.get(country, YP_SEARCH_URLS["USA"])

        try:
            page_num = 1
            current_url = search_url

            while len(leads) < max_leads and page_num <= settings.SCRAPER_MAX_PAGES:
                logger.info("yp_scraping_page", page=page_num, url=current_url)

                try:
                    html = await self._fetch_with_retry(current_url)
                except Exception as e:
                    logger.warning("yp_fetch_failed", page=page_num, error=str(e))
                    break

                soup = BeautifulSoup(html, "lxml")
                raw_companies = self._parse_listing_page(soup, country, current_url)

                if not raw_companies:
                    logger.info("yp_no_more_results", page=page_num)
                    break

                logger.info("yp_found_companies", count=len(raw_companies), page=page_num)

                for company in raw_companies:
                    if len(leads) >= max_leads:
                        break
                    if company.website_url:
                        email_result = await extract_emails_from_website(
                            company.website_url, company.company_name, self._http_client
                        )
                        if email_result.primary_email:
                            leads.append(company)
                            leads_scraped_total.labels(platform="yellowpages").inc()
                    await asyncio.sleep(2)

                next_url = self._get_next_page_url(soup, current_url)
                if not next_url:
                    break
                current_url = next_url
                page_num += 1
                await asyncio.sleep(10)  # Rate limiting

            scraper_runs_total.labels(platform="yellowpages", status="success").inc()

        except Exception as e:
            logger.error("yp_scraper_error", error=str(e))
            scraper_runs_total.labels(platform="yellowpages", status="failed").inc()
            raise
        finally:
            await self._http_client.aclose()

        return leads

    def _parse_listing_page(
        self, soup: BeautifulSoup, country: str, page_url: str
    ) -> List[ScrapedLead]:
        companies = []

        cards = soup.select(YP_RESULT_CARD)
        for card in cards:
            try:
                # Company name
                name_el = card.select_one(YP_COMPANY_NAME)
                if not name_el:
                    continue
                name = name_el.get_text(strip=True)
                if not name:
                    continue

                # Website URL
                website_el = card.select_one(YP_WEBSITE)
                website_url = None
                if website_el:
                    href = website_el.get("href", "")
                    # YP wraps in redirect: extract actual URL
                    match = re.search(r"url=([^&]+)", href)
                    if match:
                        from urllib.parse import unquote
                        website_url = unquote(match.group(1))
                    elif href.startswith("http"):
                        website_url = href

                if not website_url:
                    continue

                # Phone
                phone_el = card.select_one(YP_PHONE)
                phone = phone_el.get_text(strip=True) if phone_el else None

                # Categories / Services
                cat_els = card.select(YP_CATEGORY)
                services = [c.get_text(strip=True) for c in cat_els if c.get_text(strip=True)]

                companies.append(ScrapedLead(
                    company_name=name,
                    website_url=self.normalize_url(website_url),
                    country=country,
                    source_platform=self.platform_name,
                    source_url=page_url,
                    phone=phone,
                    services_offered=services[:5],
                ))

            except Exception as e:
                logger.debug("yp_card_parse_error", error=str(e))
                continue

        return companies

    def _get_next_page_url(self, soup: BeautifulSoup, current_url: str) -> Optional[str]:
        next_el = soup.select_one(YP_NEXT_PAGE)
        if next_el:
            href = next_el.get("href", "")
            if href:
                return urljoin(self.base_url, href)
        return None

    async def _fetch_with_retry(self, url: str, max_retries: int = 3) -> str:
        last_err = None
        for attempt in range(max_retries):
            try:
                response = await self._http_client.get(url)
                response.raise_for_status()
                return response.text
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 429:
                    wait = 60 * (attempt + 1)
                    logger.warning("yp_rate_limited", wait=wait)
                    await asyncio.sleep(wait)
                last_err = e
            except Exception as e:
                last_err = e
                await asyncio.sleep(5 * (attempt + 1))

        raise RuntimeError(f"YP fetch failed after {max_retries} retries: {last_err}")

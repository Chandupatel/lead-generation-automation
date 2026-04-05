"""
app/modules/scraper/base.py
Abstract base class for all platform scrapers.
Handles Playwright setup, anti-detection, proxy rotation, and human simulation.
"""
from __future__ import annotations

import asyncio
import random
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import urlparse

import tldextract
from fake_useragent import UserAgent
from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_ua = UserAgent()

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.5; rv:125.0) Gecko/20100101 Firefox/125.0",
]


@dataclass
class ScrapedLead:
    company_name: str
    website_url: str
    country: str
    source_platform: str
    source_url: str
    phone: Optional[str] = None
    linkedin_url: Optional[str] = None
    instagram_url: Optional[str] = None
    employee_count_raw: Optional[str] = None
    founded_year: Optional[int] = None
    services_offered: List[str] = field(default_factory=list)
    rating: Optional[float] = None
    review_count: Optional[int] = None

    @property
    def website_domain(self) -> str:
        extracted = tldextract.extract(self.website_url)
        return f"{extracted.domain}.{extracted.suffix}".lower()


class BaseScraper(ABC):
    """
    Abstract base scraper.
    Subclasses implement `scrape_platform` to return a list of ScrapedLead.
    """

    platform_name: str = "base"
    base_url: str = ""

    def __init__(self):
        self._proxy_pool = settings.proxy_list
        self._proxy_index = 0

    async def scrape(self, max_leads: int = 50, country: str = "USA") -> List[ScrapedLead]:
        """Public entry point — wraps platform scraping with error handling."""
        logger.info("scraper_starting", platform=self.platform_name, max_leads=max_leads, country=country)
        try:
            leads = await self.scrape_platform(max_leads=max_leads, country=country)
            logger.info("scraper_complete", platform=self.platform_name, leads_found=len(leads))
            return leads
        except Exception as e:
            logger.error("scraper_failed", platform=self.platform_name, error=str(e))
            raise

    @abstractmethod
    async def scrape_platform(self, max_leads: int, country: str) -> List[ScrapedLead]:
        """Platform-specific scraping logic. Must be implemented by subclasses."""
        ...

    # ── Playwright Browser Management ────────────────────────────

    async def create_browser_context(self, browser: Browser) -> BrowserContext:
        """Create a stealth browser context with anti-detection measures."""
        proxy_config = self._get_next_proxy()

        context_args = {
            "user_agent": random.choice(USER_AGENTS),
            "viewport": {"width": random.randint(1280, 1920), "height": random.randint(720, 1080)},
            "locale": "en-US",
            "timezone_id": "America/New_York",
            "java_script_enabled": True,
            "ignore_https_errors": True,
            "extra_http_headers": {
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "gzip, deflate, br",
                "DNT": "1",
            },
        }

        if proxy_config:
            context_args["proxy"] = {"server": proxy_config}

        context = await browser.new_context(**context_args)

        # Inject stealth scripts
        await context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            Object.defineProperty(navigator, 'plugins', { get: () => [1,2,3,4,5] });
            Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
            window.chrome = { runtime: {} };
            Object.defineProperty(navigator, 'permissions', {
                get: () => ({ query: async () => ({ state: 'granted' }) })
            });
        """)

        return context

    async def human_scroll(self, page: Page) -> None:
        """Simulate human-like scrolling."""
        total_height = await page.evaluate("document.body.scrollHeight")
        viewport_height = page.viewport_size["height"] if page.viewport_size else 768
        scroll_steps = random.randint(3, 6)

        for i in range(scroll_steps):
            scroll_to = int((i + 1) * total_height / scroll_steps)
            await page.evaluate(f"window.scrollTo(0, {scroll_to})")
            await self.random_delay(0.3, 1.2)

        # Scroll back up slightly
        await page.evaluate(f"window.scrollTo(0, {random.randint(0, 300)})")

    async def random_delay(self, min_s: float = 1.5, max_s: float = 4.5) -> None:
        """Wait a random duration to simulate human timing."""
        await asyncio.sleep(random.uniform(min_s, max_s))

    async def safe_navigate(
        self, page: Page, url: str, wait_until: str = "domcontentloaded"
    ) -> bool:
        """Navigate with error handling and timeout."""
        try:
            await page.goto(url, wait_until=wait_until, timeout=settings.SCRAPER_PAGE_TIMEOUT_MS)
            await self.random_delay(1.0, 2.5)
            return True
        except Exception as e:
            logger.warning("navigation_failed", url=url, error=str(e))
            return False

    def _get_next_proxy(self) -> Optional[str]:
        if not self._proxy_pool:
            return None
        proxy = self._proxy_pool[self._proxy_index % len(self._proxy_pool)]
        self._proxy_index += 1
        return proxy

    @staticmethod
    def extract_domain(url: str) -> str:
        extracted = tldextract.extract(url)
        return f"{extracted.domain}.{extracted.suffix}".lower()

    @staticmethod
    def normalize_url(url: str) -> str:
        if not url:
            return ""
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        return url.rstrip("/")

"""
app/modules/scraper/base.py
Abstract base class for all platform scrapers.
Handles Playwright setup, anti-detection, proxy rotation, and human simulation.
"""
from __future__ import annotations

import asyncio
import random
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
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
    # ── Directory-sourced enrichment fields (req §2.9) ────────────
    hourly_rate_range: Optional[str] = None      # e.g. "$50-$99/hr"
    min_project_size: Optional[str] = None       # e.g. "$10,000+"
    tech_specializations: List[str] = field(default_factory=list)
    team_size_range: Optional[str] = None

    @property
    def website_domain(self) -> str:
        extracted = tldextract.extract(self.website_url)
        return f"{extracted.domain}.{extracted.suffix}".lower()


# ── robots.txt support (req §5.4) ────────────────────────────────
#
# Policy:
#   * 2xx robots.txt  → parse and obey.
#   * 4xx robots.txt  → no rules published, treat as allow-all (RFC 9309 §2.3.1.3).
#   * 5xx / network   → FAIL CLOSED. We do not scrape a site we cannot verify.
#                       RFC 9309 says a crawler *may* treat 5xx as full disallow;
#                       for a commercial scraper that is the defensible choice.
#
# Results are cached per-origin for ROBOTS_CACHE_TTL_S so we fetch robots.txt
# once per origin per run rather than once per request.

ROBOTS_CACHE_TTL_S = 3600
ROBOTS_FETCH_TIMEOUT_S = 10.0
ROBOTS_USER_AGENT = "*"

# origin -> (RobotFileParser | None, fetched_at, allow_all_fallback)
_robots_cache: Dict[str, Tuple[Optional[RobotFileParser], float, bool]] = {}
_robots_lock = asyncio.Lock()


def _origin_of(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


async def _load_robots(origin: str) -> Tuple[Optional[RobotFileParser], bool]:
    """
    Fetch and parse /robots.txt for an origin.
    Returns (parser, allow_all). allow_all=True means "no rules, everything permitted".
    Raises nothing — network failures return (None, False) i.e. deny.
    """
    robots_url = urljoin(origin, "/robots.txt")
    try:
        async with httpx.AsyncClient(
            timeout=ROBOTS_FETCH_TIMEOUT_S, follow_redirects=True
        ) as client:
            resp = await client.get(
                robots_url, headers={"User-Agent": random.choice(USER_AGENTS)}
            )
    except Exception as e:
        logger.warning("robots_fetch_failed", origin=origin, error=str(e))
        return None, False

    if 400 <= resp.status_code < 500:
        logger.info("robots_not_published", origin=origin, status=resp.status_code)
        return None, True

    if resp.status_code >= 500:
        logger.warning("robots_server_error", origin=origin, status=resp.status_code)
        return None, False

    parser = RobotFileParser()
    try:
        parser.parse(resp.text.splitlines())
    except Exception as e:
        logger.warning("robots_parse_failed", origin=origin, error=str(e))
        return None, False

    return parser, False


async def check_robots_allowed(url: str, user_agent: str = ROBOTS_USER_AGENT) -> bool:
    """
    Return True if `url` may be fetched according to the origin's robots.txt.

    Shared helper used by *all* scrapers (req §5.4). Caches per-origin.
    Fails closed on network/5xx errors — see policy note above.
    """
    origin = _origin_of(url)
    if not origin.startswith("http"):
        return False

    now = time.monotonic()
    async with _robots_lock:
        cached = _robots_cache.get(origin)
        if cached and (now - cached[1]) < ROBOTS_CACHE_TTL_S:
            parser, _, allow_all = cached
        else:
            parser, allow_all = await _load_robots(origin)
            _robots_cache[origin] = (parser, now, allow_all)

    if allow_all:
        return True
    if parser is None:
        return False

    try:
        allowed = parser.can_fetch(user_agent, url)
    except Exception as e:
        logger.warning("robots_can_fetch_failed", url=url, error=str(e))
        return False

    if not allowed:
        logger.info("robots_disallowed", url=url)
    return allowed


def clear_robots_cache() -> None:
    """Test helper — drop all cached robots.txt decisions."""
    _robots_cache.clear()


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

    async def check_robots_allowed(self, url: str) -> bool:
        """Instance-level wrapper around the shared robots.txt check."""
        return await check_robots_allowed(url)

    async def safe_navigate(
        self, page: Page, url: str, wait_until: str = "domcontentloaded"
    ) -> bool:
        """
        Navigate with error handling and timeout.

        Enforces robots.txt before every request (req §5.4). Because every
        existing scraper already routes through this method, the three legacy
        scrapers (yelp, clutch, yellowpages) inherit enforcement for free.
        """
        if settings.SCRAPER_RESPECT_ROBOTS and not await check_robots_allowed(url):
            logger.warning(
                "navigation_blocked_by_robots", platform=self.platform_name, url=url
            )
            return False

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

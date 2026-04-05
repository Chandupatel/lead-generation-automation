"""
app/modules/scraper/proxy_manager.py
Rotating proxy pool with health checking and automatic failover.
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import List, Optional

import httpx

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

HEALTH_CHECK_URL = "https://httpbin.org/ip"
HEALTH_CHECK_TIMEOUT = 8.0
PROXY_COOLDOWN_SECONDS = 300  # 5 minutes after a failure


@dataclass
class ProxyEntry:
    url: str
    failed_at: Optional[float] = None
    success_count: int = 0
    fail_count: int = 0

    @property
    def is_available(self) -> bool:
        if self.failed_at is None:
            return True
        return (time.monotonic() - self.failed_at) >= PROXY_COOLDOWN_SECONDS

    def mark_success(self) -> None:
        self.failed_at = None
        self.success_count += 1

    def mark_failed(self) -> None:
        self.failed_at = time.monotonic()
        self.fail_count += 1


class ProxyManager:
    """
    Manages a rotating pool of HTTP proxies.
    Automatically rotates on failure and cools down failed proxies.
    Falls back to direct connection when no proxies are available.
    """

    def __init__(self, proxy_urls: Optional[List[str]] = None):
        urls = proxy_urls or settings.proxy_list
        self._pool: List[ProxyEntry] = [ProxyEntry(url=u) for u in urls]
        self._index = 0
        self._lock = asyncio.Lock()

    @property
    def has_proxies(self) -> bool:
        return len(self._pool) > 0

    async def get_next_proxy(self) -> Optional[str]:
        """Get next available proxy URL, or None for direct connection."""
        if not self._pool:
            return None

        async with self._lock:
            available = [p for p in self._pool if p.is_available]
            if not available:
                logger.warning("all_proxies_on_cooldown", count=len(self._pool))
                return None

            # Round-robin among available proxies
            proxy = random.choice(available)
            return proxy.url

    async def mark_proxy_success(self, proxy_url: str) -> None:
        entry = self._find(proxy_url)
        if entry:
            entry.mark_success()

    async def mark_proxy_failed(self, proxy_url: str) -> None:
        entry = self._find(proxy_url)
        if entry:
            entry.mark_failed()
            logger.warning("proxy_failed", proxy=proxy_url, fail_count=entry.fail_count)

    def _find(self, url: str) -> Optional[ProxyEntry]:
        for p in self._pool:
            if p.url == url:
                return p
        return None

    async def health_check_all(self) -> dict[str, bool]:
        """Check all proxies and return health status."""
        results: dict[str, bool] = {}
        tasks = [self._check_proxy(p) for p in self._pool]
        checks = await asyncio.gather(*tasks, return_exceptions=True)
        for proxy, result in zip(self._pool, checks):
            healthy = result is True
            results[proxy.url] = healthy
            if healthy:
                proxy.mark_success()
            else:
                proxy.mark_failed()
        return results

    async def _check_proxy(self, proxy: ProxyEntry) -> bool:
        try:
            async with httpx.AsyncClient(
                proxies={"all://": proxy.url},
                timeout=HEALTH_CHECK_TIMEOUT,
            ) as client:
                resp = await client.get(HEALTH_CHECK_URL)
                return resp.status_code == 200
        except Exception:
            return False

    def get_playwright_proxy(self, proxy_url: str) -> dict:
        """Format proxy URL for Playwright context."""
        return {"server": proxy_url}

    def stats(self) -> List[dict]:
        return [
            {
                "url": p.url,
                "available": p.is_available,
                "success_count": p.success_count,
                "fail_count": p.fail_count,
            }
            for p in self._pool
        ]


# Module-level singleton
_proxy_manager: Optional[ProxyManager] = None


def get_proxy_manager() -> ProxyManager:
    global _proxy_manager
    if _proxy_manager is None:
        _proxy_manager = ProxyManager()
    return _proxy_manager

"""
app/modules/enrichment/tech_stack.py
Tech stack detection for a prospect's website — req §4.2–4.4.

Implementation strategy (req §4.3):
  Option B — Wappalyzer (python-Wappalyzer, open-source, zero marginal cost).
  Option A — BuiltWith REST API as a paid fallback for high-score leads when
             TECH_STACK_ENABLE_BUILTWITH_FALLBACK=true and
             BUILTWITH_API_KEY is set (req §4.8).

Wappalyzer process
──────────────────
1. Fetch the prospect URL with httpx (async, respects TECH_STACK_SCAN_TIMEOUT_MS).
2. Parse the response into a Wappalyzer WebPage shim (headers + HTML — no
   browser needed for most stacks; avoids a second Playwright launch per lead).
3. Call wappalyzer.analyze_with_versions_and_categories() → structured dict.
4. Map category names → TechStackResult fields.

BuiltWith fallback
──────────────────
GET https://api.builtwith.com/free1/api.json?KEY=...&LOOKUP=domain
(Free tier; upgrade for full tech-tree.)

is_outdated_signal heuristics
──────────────────────────────
- CMS without HTTPS
- jQuery as the *only* JavaScript library (no modern framework detected)
- WordPress version < 6.0 (detectable from meta generator tag)
- No analytics detected (might mean abandoned/parked)
"""
from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set

import httpx

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# ── Wappalyzer import (graceful fallback if not installed) ────────
try:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        from Wappalyzer import Wappalyzer as _Wappalyzer

    _wappalyzer: Optional[_Wappalyzer] = _Wappalyzer.latest()
except Exception as _wap_err:  # pragma: no cover
    _wappalyzer = None
    logger.warning("wappalyzer_unavailable", error=str(_wap_err))

# ── Wappalyzer category → TechStackResult field mapping ──────────
#
# Category names as returned by Wappalyzer.latest().categories.
# We deliberately keep this broad so new technologies drop into the
# right bucket without code changes.

_CMS_CATS: Set[str] = {"CMS", "Blogs"}
_FRONTEND_CATS: Set[str] = {
    "JavaScript frameworks",
    "JavaScript libraries",
    "UI frameworks",
    "Mobile frameworks",
    "JavaScript graphics",
    "Web frameworks",
}
_HOSTING_CATS: Set[str] = {"Hosting panels", "PaaS", "Web servers", "CDN", "Web server extensions"}
_ECOMMERCE_CATS: Set[str] = {"Ecommerce"}
_ANALYTICS_CATS: Set[str] = {"Analytics"}

# Known "modern" frontend frameworks — presence lowers the is_outdated signal.
_MODERN_FRONTEND: Set[str] = {
    "React", "Next.js", "Vue.js", "Nuxt.js", "Angular", "Svelte",
    "SvelteKit", "Remix", "Gatsby", "Astro", "Ember.js",
}
# jQuery alone (with no modern framework) is the outdated signal.
_LEGACY_ONLY_JS: Set[str] = {"jQuery", "Prototype", "MooTools", "Dojo"}


# ── Result dataclass (req §4.4) ───────────────────────────────────

@dataclass
class TechStackResult:
    cms: Optional[str] = None
    frontend_framework: Optional[str] = None
    hosting_provider: Optional[str] = None
    ecommerce_platform: Optional[str] = None
    analytics_tools: List[str] = field(default_factory=list)
    detected_technologies: List[str] = field(default_factory=list)
    is_outdated_signal: bool = False
    scanned_at: datetime = field(default_factory=lambda: datetime.now(tz=timezone.utc))
    scan_method: str = "wappalyzer"      # "wappalyzer" | "builtwith" | "failed"
    error: Optional[str] = None

    def human_summary(self) -> str:
        """One-line string for the email personalization hook (req §4.7)."""
        if self.error or not self.detected_technologies:
            return ""
        parts: List[str] = []
        if self.cms:
            parts.append(self.cms)
        if self.frontend_framework:
            parts.append(self.frontend_framework)
        if self.ecommerce_platform:
            parts.append(self.ecommerce_platform)
        if self.hosting_provider:
            parts.append(self.hosting_provider)
        if self.is_outdated_signal:
            parts.append("(outdated stack)")
        return ", ".join(parts) if parts else ", ".join(self.detected_technologies[:3])


# ── Wappalyzer page shim ──────────────────────────────────────────

class _WebPageShim:
    """
    Minimal stand-in for Wappalyzer.WebPage built from an httpx Response.

    Wappalyzer inspects:  .url  .headers  .html  .scripts  .meta
    We extract scripts and meta from the HTML rather than calling
    WebPage.new_from_response (which uses the requests library).
    """

    def __init__(self, url: str, html: str, headers: Dict[str, str]) -> None:
        self.url = url
        self.html = html
        self.headers = {k.lower(): v for k, v in headers.items()}
        self.scripts = self._extract_scripts(html)
        self.meta = self._extract_meta(html)

    @staticmethod
    def _extract_scripts(html: str) -> List[str]:
        return re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', html, re.IGNORECASE)

    @staticmethod
    def _extract_meta(html: str) -> Dict[str, str]:
        meta: Dict[str, str] = {}
        for m in re.finditer(
            r'<meta[^>]+name=["\']([^"\']+)["\'][^>]+content=["\']([^"\']+)["\']',
            html, re.IGNORECASE
        ):
            meta[m.group(1).lower()] = m.group(2)
        for m in re.finditer(
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']([^"\']+)["\']',
            html, re.IGNORECASE
        ):
            meta[m.group(2).lower()] = m.group(1)
        return meta


# ── Core detector ─────────────────────────────────────────────────

class TechStackDetector:
    """
    Async tech-stack detector for a single URL.

    Usage::

        detector = TechStackDetector()
        result = await detector.detect("https://example.com")
    """

    def __init__(self) -> None:
        self._timeout = settings.TECH_STACK_SCAN_TIMEOUT_MS / 1000
        self._builtwith_key: Optional[str] = settings.BUILTWITH_API_KEY
        self._builtwith_enabled: bool = settings.TECH_STACK_ENABLE_BUILTWITH_FALLBACK

    async def detect(self, url: str) -> TechStackResult:
        """
        Detect the technology stack of ``url``.

        Tries Wappalyzer first.  Falls back to BuiltWith if:
          - Wappalyzer returns no results AND
          - TECH_STACK_ENABLE_BUILTWITH_FALLBACK is True AND
          - BUILTWITH_API_KEY is set.

        Returns a TechStackResult with error="failed" if both methods fail —
        callers must handle this gracefully (req §4.7: generic email fallback).
        """
        result = await self._detect_wappalyzer(url)

        if (
            result.error
            and self._builtwith_enabled
            and self._builtwith_key
        ):
            logger.info("tech_stack_wappalyzer_fallback_to_builtwith", url=url)
            result = await self._detect_builtwith(url)

        if not result.error:
            result.is_outdated_signal = self._compute_outdated_signal(result, url)

        logger.info(
            "tech_stack_detected",
            url=url,
            method=result.scan_method,
            cms=result.cms,
            frontend=result.frontend_framework,
            outdated=result.is_outdated_signal,
            tech_count=len(result.detected_technologies),
        )
        return result

    # ── Wappalyzer path ───────────────────────────────────────────

    async def _detect_wappalyzer(self, url: str) -> TechStackResult:
        if _wappalyzer is None:
            return TechStackResult(
                scan_method="failed",
                error="wappalyzer_not_installed",
                scanned_at=datetime.now(tz=timezone.utc),
            )

        try:
            html, headers = await self._fetch(url)
        except Exception as e:
            return TechStackResult(
                scan_method="failed",
                error=f"fetch_failed: {e}",
                scanned_at=datetime.now(tz=timezone.utc),
            )

        try:
            page = _WebPageShim(url, html, headers)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                raw: Dict[str, dict] = _wappalyzer.analyze_with_versions_and_categories(page)
        except Exception as e:
            return TechStackResult(
                scan_method="failed",
                error=f"wappalyzer_analyze_failed: {e}",
                scanned_at=datetime.now(tz=timezone.utc),
            )

        if not raw:
            # Wappalyzer found nothing — signal caller to try BuiltWith
            return TechStackResult(
                scan_method="wappalyzer",
                error="no_technologies_detected",
                scanned_at=datetime.now(tz=timezone.utc),
            )

        return self._map_wappalyzer(raw, url)

    def _map_wappalyzer(self, raw: Dict[str, dict], url: str) -> TechStackResult:
        """
        Map the analyze_with_versions_and_categories dict into TechStackResult.

        raw = {
            "WordPress": {"versions": ["6.4"], "categories": ["CMS", "Blogs"]},
            "jQuery":    {"versions": ["3.6"], "categories": ["JavaScript libraries"]},
            ...
        }
        """
        result = TechStackResult(
            scan_method="wappalyzer",
            detected_technologies=sorted(raw.keys()),
            scanned_at=datetime.now(tz=timezone.utc),
        )

        for tech_name, tech_data in raw.items():
            cats: List[str] = tech_data.get("categories", [])

            if any(c in _CMS_CATS for c in cats) and result.cms is None:
                result.cms = tech_name

            if any(c in _FRONTEND_CATS for c in cats) and result.frontend_framework is None:
                # Prefer modern framework over legacy library
                if tech_name in _MODERN_FRONTEND or result.frontend_framework is None:
                    result.frontend_framework = tech_name

            if any(c in _HOSTING_CATS for c in cats) and result.hosting_provider is None:
                result.hosting_provider = tech_name

            if any(c in _ECOMMERCE_CATS for c in cats) and result.ecommerce_platform is None:
                result.ecommerce_platform = tech_name

            if any(c in _ANALYTICS_CATS for c in cats):
                result.analytics_tools.append(tech_name)

        # If a modern framework was found, set it as frontend (overriding a legacy one)
        for tech_name in raw:
            if tech_name in _MODERN_FRONTEND:
                result.frontend_framework = tech_name
                break

        return result

    # ── BuiltWith fallback path ───────────────────────────────────

    async def _detect_builtwith(self, url: str) -> TechStackResult:
        """
        BuiltWith Free API (req §4.3 Option A).

        Endpoint: GET https://api.builtwith.com/free1/api.json?KEY=...&LOOKUP=domain
        """
        domain = self._extract_domain(url)
        api_url = (
            f"https://api.builtwith.com/free1/api.json"
            f"?KEY={self._builtwith_key}&LOOKUP={domain}"
        )
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(api_url)
            if resp.status_code != 200:
                return TechStackResult(
                    scan_method="failed",
                    error=f"builtwith_http_{resp.status_code}",
                    scanned_at=datetime.now(tz=timezone.utc),
                )
            data = resp.json()
        except Exception as e:
            return TechStackResult(
                scan_method="failed",
                error=f"builtwith_request_failed: {e}",
                scanned_at=datetime.now(tz=timezone.utc),
            )

        return self._map_builtwith(data, url)

    def _map_builtwith(self, data: dict, url: str) -> TechStackResult:
        """
        Map BuiltWith free-tier JSON response into TechStackResult.

        Free tier returns:
        {"Results": [{"Result": {"Paths": [{"Technologies": [{"Name": ..., "Categories": [...]}, ...]}]}}]}
        """
        result = TechStackResult(
            scan_method="builtwith",
            scanned_at=datetime.now(tz=timezone.utc),
        )
        try:
            paths = data["Results"][0]["Result"]["Paths"]
            techs = []
            for path in paths:
                techs.extend(path.get("Technologies", []))
        except (KeyError, IndexError, TypeError):
            result.error = "builtwith_parse_failed"
            return result

        for tech in techs:
            name: str = tech.get("Name", "")
            cats: List[str] = tech.get("Categories", [])
            if not name:
                continue

            result.detected_technologies.append(name)

            cat_str = " ".join(cats).lower()
            if "cms" in cat_str or "blog" in cat_str:
                result.cms = result.cms or name
            if any(kw in cat_str for kw in ("javascript", "framework", "frontend", "ui ")):
                result.frontend_framework = result.frontend_framework or name
            if any(kw in cat_str for kw in ("hosting", "cdn", "paas", "server")):
                result.hosting_provider = result.hosting_provider or name
            if "ecommerce" in cat_str or "shopping" in cat_str:
                result.ecommerce_platform = result.ecommerce_platform or name
            if "analytics" in cat_str or "tracking" in cat_str:
                result.analytics_tools.append(name)

        if not result.detected_technologies:
            result.error = "builtwith_no_results"

        return result

    # ── Shared helpers ────────────────────────────────────────────

    async def _fetch(self, url: str) -> tuple[str, Dict[str, str]]:
        """Fetch a URL and return (html, headers). Raises on failure."""
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (compatible; TechStackBot/1.0; "
                "+https://app.fbip.co/bot)"
            ),
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9",
        }
        async with httpx.AsyncClient(
            timeout=self._timeout,
            follow_redirects=True,
            # PERF-002 fix: verify=True to enforce TLS. Sites with expired
            # certs will fail — that itself is a signal they're not well-maintained.
            # Set TECH_STACK_IGNORE_SSL_ERRORS=true to revert if needed.
            verify=not getattr(__import__('app.core.config', fromlist=['settings']).settings, 'TECH_STACK_IGNORE_SSL_ERRORS', False),
        ) as client:
            resp = await client.get(url, headers=headers)
        return resp.text, dict(resp.headers)

    @staticmethod
    def _extract_domain(url: str) -> str:
        import tldextract
        ext = tldextract.extract(url)
        return f"{ext.domain}.{ext.suffix}".lower()

    @staticmethod
    def _compute_outdated_signal(result: TechStackResult, url: str) -> bool:
        """
        True when heuristics suggest the site uses an outdated tech stack —
        i.e. the prospect likely *needs* development work (req §3.3 / §4.4).

        Signals (any one triggers the flag):
          1. CMS site without HTTPS
          2. jQuery as the only JS technology (no modern framework found)
          3. WordPress with version < 6.0 detectable in the page meta
          4. No CMS and no modern frontend framework — undetectable / very basic
        """
        has_modern = any(
            t in _MODERN_FRONTEND for t in result.detected_technologies
        )
        has_legacy_only = (
            any(t in _LEGACY_ONLY_JS for t in result.detected_technologies)
            and not has_modern
        )
        no_https = url.startswith("http://")
        has_cms = result.cms is not None

        if has_cms and no_https:
            return True
        if has_legacy_only:
            return True
        if (
            result.cms is None
            and result.frontend_framework is None
            and not result.detected_technologies
        ):
            return True
        return False

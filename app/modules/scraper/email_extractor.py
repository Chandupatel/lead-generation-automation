"""
app/modules/scraper/email_extractor.py
Multi-stage email extraction pipeline per spec Section 7.5.
Stages: HTML → Contact Page → Footer/Header → AI fallback
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Set
from urllib.parse import urljoin, urlparse

import dns.resolver
import httpx
from bs4 import BeautifulSoup

from app.core.logging import get_logger
from app.core.metrics import email_extraction_total
from app.modules.ai_engine.provider import call_ai

logger = get_logger(__name__)

# RFC 5322-ish email regex (practical)
EMAIL_REGEX = re.compile(
    r"(?<![=@\w])"
    r"([a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+"
    r"@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
    r"(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+)"
    r"(?![=@\w])",
    re.IGNORECASE,
)

GENERIC_PREFIXES = {"noreply", "no-reply", "donotreply", "mailer-daemon", "postmaster"}
PREFERRED_PREFIXES = {"hello", "hi", "contact", "info", "team", "sales", "business", "inquiries", "partnerships"}

CONTACT_PAGE_PATHS = [
    "/contact", "/contact-us", "/get-in-touch", "/about", "/about-us",
    "/reach-us", "/connect", "/hire-us", "/work-with-us",
]


@dataclass
class EmailExtractionResult:
    primary_email: Optional[str]
    all_emails: List[str] = field(default_factory=list)
    extraction_stage: str = "not_found"  # html | contact | footer_header | ai | not_found
    confidence: str = "low"  # high | medium | low


async def extract_emails_from_website(
    website_url: str,
    company_name: str = "",
    http_client: Optional[httpx.AsyncClient] = None,
) -> EmailExtractionResult:
    """
    Run the full 4-stage email extraction pipeline.
    Returns primary email and all discovered emails.
    """
    own_client = http_client is None
    if own_client:
        http_client = httpx.AsyncClient(
            follow_redirects=True,
            timeout=15.0,
            headers={"User-Agent": "Mozilla/5.0 (compatible; FBIP-bot/1.0)"},
        )

    try:
        return await _run_extraction_pipeline(website_url, company_name, http_client)
    finally:
        if own_client:
            await http_client.aclose()


async def _run_extraction_pipeline(
    website_url: str,
    company_name: str,
    client: httpx.AsyncClient,
) -> EmailExtractionResult:
    all_found: Set[str] = set()
    base_url = _normalize_url(website_url)

    # ── Stage 1: Homepage HTML scan ──────────────────────────────
    try:
        html = await _fetch_html(client, base_url)
        soup = BeautifulSoup(html, "lxml")
        found = _extract_emails_from_soup(soup)
        all_found.update(found)
        if found:
            primary = _select_primary(found)
            if primary:
                email_extraction_total.labels(stage="html", result="found").inc()
                return EmailExtractionResult(
                    primary_email=primary,
                    all_emails=list(all_found),
                    extraction_stage="html",
                    confidence="high",
                )
    except Exception as e:
        logger.debug("html_extraction_failed", url=base_url, error=str(e))

    # ── Stage 2: Contact page ────────────────────────────────────
    for path in CONTACT_PAGE_PATHS:
        contact_url = urljoin(base_url, path)
        try:
            html = await _fetch_html(client, contact_url)
            soup = BeautifulSoup(html, "lxml")
            found = _extract_emails_from_soup(soup)
            all_found.update(found)
            if found:
                primary = _select_primary(found)
                if primary:
                    email_extraction_total.labels(stage="contact", result="found").inc()
                    return EmailExtractionResult(
                        primary_email=primary,
                        all_emails=list(all_found),
                        extraction_stage="contact",
                        confidence="high",
                    )
        except Exception:
            continue

    # ── Stage 3: Footer / Header ─────────────────────────────────
    try:
        html = await _fetch_html(client, base_url)
        soup = BeautifulSoup(html, "lxml")
        for tag in ["footer", "header", "nav"]:
            section = soup.find(tag)
            if section:
                found = _extract_emails_from_soup(section)
                all_found.update(found)

        if all_found:
            primary = _select_primary(all_found)
            if primary:
                email_extraction_total.labels(stage="footer_header", result="found").inc()
                return EmailExtractionResult(
                    primary_email=primary,
                    all_emails=list(all_found),
                    extraction_stage="footer_header",
                    confidence="medium",
                )
    except Exception as e:
        logger.debug("footer_extraction_failed", url=base_url, error=str(e))

    # ── Stage 4: AI Fallback ─────────────────────────────────────
    try:
        html = await _fetch_html(client, base_url)
        soup = BeautifulSoup(html, "lxml")
        page_text = soup.get_text(separator=" ", strip=True)[:3000]

        messages = [
            {
                "role": "system",
                "content": (
                    "You are a data extraction assistant. Extract the primary business contact "
                    "email address from website content. Return ONLY the email address, nothing else. "
                    "If no email is found, return exactly: null"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Website: {base_url}\nCompany: {company_name}\n\nContent:\n{page_text}"
                ),
            },
        ]
        ai_response = await call_ai(messages, max_tokens=50, temperature=0.0, use_case="email_extraction")
        ai_email = ai_response.strip().lower()

        if ai_email and ai_email != "null" and _is_valid_email(ai_email):
            all_found.add(ai_email)
            email_extraction_total.labels(stage="ai", result="found").inc()
            return EmailExtractionResult(
                primary_email=ai_email,
                all_emails=list(all_found),
                extraction_stage="ai",
                confidence="low",
            )
    except Exception as e:
        logger.debug("ai_extraction_failed", url=base_url, error=str(e))

    # ── Stage 5: Not found ───────────────────────────────────────
    email_extraction_total.labels(stage="not_found", result="not_found").inc()
    return EmailExtractionResult(
        primary_email=None,
        all_emails=list(all_found),
        extraction_stage="not_found",
        confidence="low",
    )


def _extract_emails_from_soup(soup) -> Set[str]:
    """Extract emails from BeautifulSoup object via mailto links and regex."""
    found: Set[str] = set()

    # mailto: links
    for a_tag in soup.find_all("a", href=True):
        href = a_tag["href"]
        if href.startswith("mailto:"):
            email = href[7:].split("?")[0].strip().lower()
            if _is_valid_email(email):
                found.add(email)

    # Regex on text
    text = soup.get_text(separator=" ")
    for match in EMAIL_REGEX.finditer(text):
        email = match.group(1).lower()
        if _is_valid_email(email):
            found.add(email)

    return {e for e in found if not _is_generic_and_others_exist(e, found)}


def _select_primary(emails: Set[str]) -> Optional[str]:
    """Select the best primary email from a set."""
    if not emails:
        return None

    # Filter out truly generic ones if alternatives exist
    valid = {e for e in emails if _is_valid_email(e)}
    if not valid:
        return None

    # Prefer contact-type prefixes
    for email in valid:
        prefix = email.split("@")[0].lower()
        if prefix in PREFERRED_PREFIXES:
            return email

    # Filter out noreply etc.
    non_generic = {e for e in valid if e.split("@")[0].lower() not in GENERIC_PREFIXES}
    if non_generic:
        return min(non_generic, key=len)

    return min(valid, key=len)


def _is_valid_email(email: str) -> bool:
    """Basic email validation."""
    if not email or len(email) > 254:
        return False
    if not re.match(r"^[^@]+@[^@]+\.[^@]{2,}$", email):
        return False
    # Exclude image/file-like patterns
    if any(email.endswith(ext) for ext in [".png", ".jpg", ".gif", ".svg", ".css", ".js"]):
        return False
    return True


def _is_generic_and_others_exist(email: str, all_emails: Set[str]) -> bool:
    prefix = email.split("@")[0].lower()
    if prefix not in GENERIC_PREFIXES:
        return False
    # Only suppress if there are other non-generic options
    others = {e for e in all_emails if e.split("@")[0].lower() not in GENERIC_PREFIXES}
    return len(others) > 0


async def validate_email_mx(email: str) -> bool:
    """Validate that the email domain has valid MX records."""
    try:
        domain = email.split("@")[1]
        records = dns.resolver.resolve(domain, "MX")
        return len(records) > 0
    except Exception:
        return False


def _normalize_url(url: str) -> str:
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


async def _fetch_html(client: httpx.AsyncClient, url: str) -> str:
    response = await client.get(url, timeout=10.0)
    response.raise_for_status()
    return response.text

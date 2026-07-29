"""
app/modules/research/case_study_researcher.py
Manual-assist case study researcher — Phase 5 deliverable (req §2.6 Option B).

SCOPE DECISION (see docs/decisions/ADR-001-talent-marketplaces-descoped.md)
────────────────────────────────────────────────────────────────────────────
Toptal, Arc.dev, and Gun.io are NOT scraped as talent directories.
They are supply-side marketplaces that do not list companies needing dev work.

This module implements the narrow Option B from §2.6: it fetches ONLY the
public case-study / client-success pages of these platforms to extract the
names of companies that have publicly stated they hired dev talent.

These companies:
  - Have demonstrated willingness to use external dev resources
  - Are real, named, identifiable businesses
  - Are warm leads (higher signal than cold directory entries)

Limitations (why this is NOT automated like the other scrapers):
  - Volume is low: tens of case studies, not thousands of listings
  - Client names require manual verification before outreach
  - The same company may appear across multiple platforms (deduplicate)
  - Toptal/Arc.dev clients skew enterprise (>200 employees) — may not fit
    FBIP's target band; each lead needs human review before campaign enrolment

Pipeline difference from automated scrapers
───────────────────────────────────────────
  Automated scrapers → CampaignStatusEnum.NEW (eligible for email pipeline)
  Case study leads   → CampaignStatusEnum.NEEDS_REVIEW + warm_lead=True
                       Human must promote to NEW before any email is sent.

This is enforced in CaseStudyResearcher.save_lead() and cannot be bypassed.

robots.txt
──────────
check_robots_allowed() is called before every request, same as all scrapers.
Case study pages are public on all three platforms; authentication is NOT
used or attempted.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import httpx

from app.core.config import settings
from app.core.logging import get_logger
from app.modules.scraper.base import check_robots_allowed

logger = get_logger(__name__)

# ── Case study page URLs ──────────────────────────────────────────
# Only public, unauthenticated pages are targeted.

CASE_STUDY_SOURCES: Dict[str, Dict] = {
    "toptal": {
        "url": "https://www.toptal.com/case-studies",
        "client_name_patterns": [
            # Toptal case study titles are typically "<Client> + <outcome>"
            # We extract the leading capitalised noun phrase before connectors.
            r"^([A-Z][A-Za-z0-9\s&.,'-]{2,50?}?)(?:\s+(?:uses|chose|achieved|reduced|scaled|grew|built|hired|increased|improved|leveraged|partners with|worked with))",
            r'"([A-Z][A-Za-z0-9\s&.,\'-]{2,50?})"',   # Quoted client name
        ],
        "card_selector_hints": ["case-study", "client-story", "success-story"],
    },
    "arc_dev": {
        "url": "https://arc.dev/clients",
        "client_name_patterns": [
            r"^([A-Z][A-Za-z0-9\s&.,'-]{2,50?}?)(?:\s+(?:hired|found|used|built|scaled|raised|grew))",
            r'client[s]?\s+like\s+([A-Z][A-Za-z0-9\s&.,\'-]{2,40?})',
        ],
        "card_selector_hints": ["client", "company", "case"],
    },
    "gun_io": {
        "url": "https://gun.io/case-studies",
        "client_name_patterns": [
            r"^([A-Z][A-Za-z0-9\s&.,'-]{2,50?})(?:\s+(?:Case Study|Story|Success))",
            r'([A-Z][A-Za-z0-9\s&.,\'-]{2,40?})\s+(?:uses|trusted)\s+Gun\.io',
        ],
        "card_selector_hints": ["case-study", "client", "story"],
    },
}

# Companies that frequently appear in case studies but are not outreach targets
# (too large, or are themselves dev platforms).
KNOWN_NON_TARGETS: frozenset = frozenset({
    "Google", "Microsoft", "Apple", "Amazon", "Meta", "Facebook",
    "Netflix", "Airbnb", "Uber", "Stripe", "Slack", "Dropbox",
    "Twitter", "LinkedIn", "Salesforce", "Oracle", "IBM", "SAP",
    "Toptal", "Arc.dev", "Arc", "Gun.io",
})

# Minimum/maximum character length of a plausible company name
_NAME_MIN_LEN = 3
_NAME_MAX_LEN = 60


# ── Result dataclass ──────────────────────────────────────────────

@dataclass
class CaseStudyLead:
    """A warm lead extracted from a case study page."""
    company_name: str
    source_platform: str         # "toptal" | "arc_dev" | "gun_io"
    source_url: str              # URL of the case study page
    country: str = "USA"         # default; human should verify and update
    warm_lead: bool = True       # always True for case-study leads
    research_notes: str = ""     # context extracted from case study snippet
    extracted_at: datetime = field(
        default_factory=lambda: datetime.now(tz=timezone.utc)
    )


# ── Researcher ────────────────────────────────────────────────────

class CaseStudyResearcher:
    """
    Fetches public case-study pages from talent platforms and extracts
    client company names as warm leads.

    Usage::

        researcher = CaseStudyResearcher()
        leads = await researcher.research(platforms=["toptal", "arc_dev"])
        # leads is List[CaseStudyLead] — not persisted yet
        # Pass to save_leads() to write to DB (all land in NEEDS_REVIEW)
    """

    def __init__(self) -> None:
        self._timeout = settings.TECH_STACK_SCAN_TIMEOUT_MS / 1000
        self._headers = {
            "User-Agent": (
                "Mozilla/5.0 (compatible; FBIPResearchBot/1.0; "
                "+https://fbip.co/research)"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }

    async def research(
        self,
        platforms: Optional[List[str]] = None,
        country: str = "USA",
    ) -> List[CaseStudyLead]:
        """
        Fetch case-study pages for the given platforms and return extracted leads.

        ``platforms`` defaults to all three if not specified.
        Results are deduplicated by company name (case-insensitive) within the run.
        """
        targets = platforms or list(CASE_STUDY_SOURCES.keys())
        all_leads: List[CaseStudyLead] = []
        seen_names: set = set()

        for platform in targets:
            if platform not in CASE_STUDY_SOURCES:
                logger.warning("case_study_unknown_platform", platform=platform)
                continue

            try:
                leads = await self._research_platform(platform, country)
                for lead in leads:
                    key = lead.company_name.lower().strip()
                    if key not in seen_names:
                        seen_names.add(key)
                        all_leads.append(lead)
                logger.info(
                    "case_study_research_complete",
                    platform=platform,
                    extracted=len(leads),
                )
            except Exception as e:
                logger.error(
                    "case_study_research_failed",
                    platform=platform,
                    error=str(e),
                )
                continue

            # Brief pause between platforms to be respectful
            await asyncio.sleep(5)

        logger.info(
            "case_study_research_all_complete",
            total_unique=len(all_leads),
            platforms=targets,
        )
        return all_leads

    async def _research_platform(
        self, platform: str, country: str
    ) -> List[CaseStudyLead]:
        config = CASE_STUDY_SOURCES[platform]
        url = config["url"]

        # robots.txt check — same rule as automated scrapers
        if not await check_robots_allowed(url):
            logger.warning(
                "case_study_robots_disallowed",
                platform=platform,
                url=url,
            )
            return []

        html = await self._fetch(url)
        if not html:
            return []

        return self._extract_leads(html, platform, url, country, config)

    def _extract_leads(
        self,
        html: str,
        platform: str,
        source_url: str,
        country: str,
        config: dict,
    ) -> List[CaseStudyLead]:
        """
        Extract client company names from case-study page HTML using:
        1. Link text heuristics (case-study card titles are often company names)
        2. Regex patterns against visible text
        """
        leads: List[CaseStudyLead] = []
        seen: set = set()

        # Strategy 1: extract text from links that look like case-study cards
        hints = config.get("card_selector_hints", [])
        card_texts = self._extract_card_titles(html, hints)

        # Strategy 2: apply regex patterns to full page text
        page_text = re.sub(r"<[^>]+>", " ", html)   # strip tags
        page_text = re.sub(r"\s+", " ", page_text)   # normalise whitespace

        candidate_names: List[Tuple[str, str]] = []  # (name, snippet)

        for text_block in [page_text] + card_texts:
            for pattern in config["client_name_patterns"]:
                for m in re.finditer(pattern, text_block, re.MULTILINE):
                    name = m.group(1).strip()
                    # Capture a short snippet for research_notes
                    start = max(0, m.start() - 60)
                    end = min(len(text_block), m.end() + 120)
                    snippet = text_block[start:end].strip()
                    candidate_names.append((name, snippet))

        for name, snippet in candidate_names:
            cleaned = self._clean_name(name)
            if not cleaned:
                continue
            key = cleaned.lower()
            if key in seen:
                continue
            seen.add(key)
            leads.append(
                CaseStudyLead(
                    company_name=cleaned,
                    source_platform=platform,
                    source_url=source_url,
                    country=country,
                    warm_lead=True,
                    research_notes=snippet[:300],
                )
            )

        return leads

    @staticmethod
    def _extract_card_titles(html: str, hints: List[str]) -> List[str]:
        """
        Pull inner text from <a> or <h2>/<h3> tags whose href or class
        contains a hint word (e.g. "case-study", "client").
        """
        texts = []
        hint_re = "|".join(re.escape(h) for h in hints) if hints else "case"

        # Links with hinted hrefs
        for m in re.finditer(
            rf'<a[^>]+href="[^"]*(?:{hint_re})[^"]*"[^>]*>(.*?)</a>',
            html,
            re.IGNORECASE | re.DOTALL,
        ):
            inner = re.sub(r"<[^>]+>", " ", m.group(1)).strip()
            if inner:
                texts.append(inner)

        # h2/h3 tags inside divs with hinted class names
        for m in re.finditer(
            rf'<(?:div|article|li|section)[^>]+class="[^"]*(?:{hint_re})[^"]*"[^>]*>'
            r"(.*?)</(?:div|article|li|section)>",
            html,
            re.IGNORECASE | re.DOTALL,
        ):
            inner = m.group(1)
            for heading in re.finditer(
                r"<h[2-4][^>]*>(.*?)</h[2-4]>", inner, re.IGNORECASE | re.DOTALL
            ):
                text = re.sub(r"<[^>]+>", " ", heading.group(1)).strip()
                if text:
                    texts.append(text)

        return texts

    @staticmethod
    def _clean_name(raw: str) -> Optional[str]:
        """
        Normalise and validate a candidate company name.
        Returns None if the name fails quality checks.
        """
        name = raw.strip().strip(".,;:\"'")
        name = re.sub(r"\s+", " ", name)

        # Length guard
        if not (_NAME_MIN_LEN <= len(name) <= _NAME_MAX_LEN):
            return None

        # Must start with a capital letter
        if not name[0].isupper():
            return None

        # Reject known non-targets
        if name in KNOWN_NON_TARGETS:
            return None

        # Reject if it looks like a sentence fragment (has verb endings)
        filler = re.compile(
            r"\b(the|a|an|and|or|but|if|then|to|of|for|in|with|by|at|from|"
            r"their|they|we|our|your|it|its|this|that|these|those)\b",
            re.IGNORECASE,
        )
        word_count = len(name.split())
        filler_count = len(filler.findall(name))
        if word_count > 1 and filler_count / word_count > 0.4:
            return None

        return name

    async def _fetch(self, url: str) -> Optional[str]:
        """Fetch a URL and return HTML text, or None on failure."""
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=True,
            ) as client:
                resp = await client.get(url, headers=self._headers)
            if resp.status_code == 200:
                return resp.text
            logger.warning(
                "case_study_fetch_failed",
                url=url,
                status=resp.status_code,
            )
        except Exception as e:
            logger.error("case_study_fetch_error", url=url, error=str(e))
        return None

    # ── DB persistence ────────────────────────────────────────────

    async def save_leads(
        self,
        db,   # AsyncSession
        leads: List[CaseStudyLead],
    ) -> Tuple[int, int]:
        """
        Persist CaseStudyLead records to the DB as MANUAL-source leads.

        ALL case-study leads land in CampaignStatusEnum.NEEDS_REVIEW and have
        warm_lead=True.  This is intentional and cannot be changed here —
        a human must promote each lead to NEW before any email is sent.

        Returns (saved, skipped_duplicate).
        """
        from sqlalchemy import select
        from app.db.models import (
            CampaignStatusEnum,
            CountryEnum,
            Lead,
            OutreachCampaign,
            SourcePlatformEnum,
        )
        from app.modules.scraper.lead_service import (
            compute_dedup_hash,
            extract_domain,
        )

        saved = 0
        skipped = 0

        for cs_lead in leads:
            try:
                # DATA-001 fix: Include source_platform in the dedup hash to
                # avoid collision when same company appears on multiple platforms.
                # Also include a 'case_study' marker to distinguish from scraped leads.
                slug = re.sub(r"[^a-z0-9]+", "-", cs_lead.company_name.lower()).strip("-")
                placeholder_domain = f"{slug}.casestudy.{cs_lead.source_platform}"
                dedup_hash = compute_dedup_hash(placeholder_domain, None)

                existing = await db.scalar(
                    select(Lead).where(Lead.dedup_hash == dedup_hash)
                )
                if existing:
                    skipped += 1
                    continue

                try:
                    country_enum = CountryEnum(cs_lead.country)
                except ValueError:
                    country_enum = CountryEnum.USA

                lead = Lead(
                    company_name=cs_lead.company_name,
                    website_url=f"https://{placeholder_domain}",
                    website_domain=placeholder_domain,
                    country=country_enum,
                    source_platform=SourcePlatformEnum.MANUAL,
                    source_url=cs_lead.source_url,
                    warm_lead=True,
                    manual_research_notes=(
                        f"[Case study lead via {cs_lead.source_platform}] "
                        f"{cs_lead.research_notes}"
                    ),
                    dedup_hash=dedup_hash,
                    suppressed=False,
                )
                db.add(lead)
                await db.flush()

                # Land in NEEDS_REVIEW — human must promote before outreach
                campaign = OutreachCampaign(
                    lead_id=lead.id,
                    status=CampaignStatusEnum.NEEDS_REVIEW,
                    current_step=0,
                )
                db.add(campaign)
                await db.flush()

                saved += 1
                logger.info(
                    "case_study_lead_saved",
                    company=cs_lead.company_name,
                    platform=cs_lead.source_platform,
                )

            except Exception as e:
                logger.error(
                    "case_study_lead_save_failed",
                    company=cs_lead.company_name,
                    error=str(e),
                )
                continue

        return saved, skipped

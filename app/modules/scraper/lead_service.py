"""
app/modules/scraper/lead_service.py
Lead persistence: deduplication, validation, and storage to PostgreSQL.
"""
from __future__ import annotations

import hashlib
from typing import List, Optional, Tuple
from urllib.parse import urlparse

import tldextract
from Levenshtein import distance as levenshtein_distance
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.core.metrics import leads_deduplicated_total
from app.db.models import (
    CampaignStatusEnum,
    CountryEnum,
    Lead,
    OutreachCampaign,
    SourcePlatformEnum,
    SuppressionList,
)
from app.modules.scraper.base import ScrapedLead
from app.modules.scraper.email_extractor import (
    EmailExtractionResult,
    validate_email_mx,
)

logger = get_logger(__name__)


def compute_dedup_hash(website_domain: str, primary_email: Optional[str] = None) -> str:
    """
    SHA-256 of lower(domain) + lower(email).
    If no email, hash on domain alone.
    """
    domain = website_domain.lower().strip()
    email = (primary_email or "").lower().strip()
    raw = f"{domain}:{email}"
    return hashlib.sha256(raw.encode()).hexdigest()


def extract_domain(url: str) -> str:
    extracted = tldextract.extract(url)
    if extracted.domain and extracted.suffix:
        return f"{extracted.domain}.{extracted.suffix}".lower()
    parsed = urlparse(url)
    return parsed.netloc.lower().lstrip("www.")


async def upsert_lead(
    db: AsyncSession,
    scraped: ScrapedLead,
    email_result: EmailExtractionResult,
) -> Tuple[Optional[Lead], bool]:
    """
    Insert or skip a lead based on deduplication rules.
    Returns (lead, is_new). is_new=False means it was a duplicate.
    """
    domain = extract_domain(scraped.website_url)
    primary_email = email_result.primary_email

    # Compute hash
    dedup_hash = compute_dedup_hash(domain, primary_email)

    # ── Check 1: Hash match ───────────────────────────────────────
    existing = await db.scalar(
        select(Lead).where(Lead.dedup_hash == dedup_hash)
    )
    if existing:
        leads_deduplicated_total.inc()
        logger.debug("lead_duplicate_hash", company=scraped.company_name, hash=dedup_hash[:12])
        return existing, False

    # ── Check 2: Domain match ─────────────────────────────────────
    domain_match = await db.scalar(
        select(Lead).where(Lead.website_domain == domain)
    )
    if domain_match:
        leads_deduplicated_total.inc()
        logger.debug("lead_duplicate_domain", company=scraped.company_name, domain=domain)
        return domain_match, False

    # ── Check 3: Fuzzy company name match ─────────────────────────
    if await _fuzzy_name_exists(db, scraped.company_name, scraped.country):
        leads_deduplicated_total.inc()
        logger.debug("lead_duplicate_fuzzy_name", company=scraped.company_name)
        return None, False

    # ── Check 4: Suppression list ─────────────────────────────────
    if primary_email and await _is_suppressed(db, primary_email):
        logger.info("lead_suppressed", email=primary_email)
        return None, False

    # ── MX validation ─────────────────────────────────────────────
    email_valid = None
    if primary_email:
        email_valid = await validate_email_mx(primary_email)

    # ── Create lead ───────────────────────────────────────────────
    try:
        country_enum = CountryEnum(scraped.country)
    except ValueError:
        country_enum = CountryEnum.USA

    try:
        platform_enum = SourcePlatformEnum(scraped.source_platform)
    except ValueError:
        platform_enum = SourcePlatformEnum.MANUAL

    lead = Lead(
        company_name=scraped.company_name,
        website_url=scraped.website_url,
        website_domain=domain,
        country=country_enum,
        primary_email=primary_email,
        all_emails=email_result.all_emails or [],
        phone=scraped.phone,
        linkedin_url=scraped.linkedin_url,
        instagram_url=scraped.instagram_url,
        source_platform=platform_enum,
        source_url=scraped.source_url,
        employee_count_raw=scraped.employee_count_raw,
        founded_year=scraped.founded_year,
        services_offered=scraped.services_offered or [],
        hourly_rate_range=scraped.hourly_rate_range,
        min_project_size=scraped.min_project_size,
        tech_specializations=scraped.tech_specializations or [],
        team_size_range=scraped.team_size_range,
        dedup_hash=dedup_hash,
        email_valid=email_valid,
        suppressed=False,
    )

    db.add(lead)
    await db.flush()  # Get the ID without committing

    # Create the initial campaign record
    if primary_email:
        campaign = OutreachCampaign(
            lead_id=lead.id,
            status=CampaignStatusEnum.NEW,
            current_step=0,
        )
        db.add(campaign)
        await db.flush()

    logger.info(
        "lead_created",
        company=scraped.company_name,
        domain=domain,
        email=primary_email,
        email_valid=email_valid,
    )
    return lead, True


async def _fuzzy_name_exists(
    db: AsyncSession, company_name: str, country: str
) -> bool:
    """
    PERF-001 fix: Use PostgreSQL similarity() for fast fuzzy name matching
    instead of loading all company names into Python memory.

    Falls back to limited Python scan if pg_trgm is unavailable.
    pg_trgm must be installed: CREATE EXTENSION IF NOT EXISTS pg_trgm;
    """
    from sqlalchemy import text
    try:
        # Use pg_trgm similarity — fast index scan if index exists
        result = await db.scalar(
            text(
                "SELECT EXISTS("
                "  SELECT 1 FROM leads "
                "  WHERE country = :country "
                "  AND similarity(lower(company_name), lower(:name)) > 0.7 "
                "  LIMIT 1"
                ")"
            ),
            {"country": country, "name": company_name},
        )
        return bool(result)
    except Exception:
        # pg_trgm not available — fall back to limited Python scan (max 200 rows)
        result = await db.execute(
            select(Lead.company_name)
            .where(Lead.country == country)
            .order_by(Lead.created_at.desc())
            .limit(200)
        )
        existing_names = [row[0] for row in result.fetchall()]
        name_lower = company_name.lower()
        for existing in existing_names:
            if levenshtein_distance(name_lower, existing.lower()) < 3:
                return True
        return False


async def _is_suppressed(db: AsyncSession, email: str) -> bool:
    result = await db.scalar(
        select(SuppressionList).where(SuppressionList.email == email.lower())
    )
    return result is not None


async def get_leads_for_outreach(
    db: AsyncSession,
    limit: int = 20,
) -> List[Lead]:
    """
    Fetch leads ready for initial outreach:
    - Have a valid primary email
    - Not suppressed
    - Have a campaign in NEW status
    """
    result = await db.execute(
        select(Lead)
        .join(OutreachCampaign, OutreachCampaign.lead_id == Lead.id)
        .where(
            Lead.primary_email.isnot(None),
            Lead.suppressed == False,
            OutreachCampaign.status == CampaignStatusEnum.NEW,
        )
        .limit(limit)
    )
    return list(result.scalars().all())

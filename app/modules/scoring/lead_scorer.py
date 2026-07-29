"""
app/modules/scoring/lead_scorer.py
Lead quality scoring — req §3.2, §3.3.

Produces a 0–100 composite score from seven weighted signals.  Leads above
LEAD_QUALITY_MIN_SCORE are cleared for the email pipeline.  Leads below it
receive status ``needs_review`` and land in a human review queue.

── Weights (req §3.3) ────────────────────────────────────────────
Signal                          Default weight
Industry / service match         20 %
Company size fit                 15 %
Website quality                  15 %
Tech stack signal (Phase 3)      20 %  — returns 0 until Phase 3 wires it in
Review / rating signal           10 %
Hiring / intent signal           10 %  — job-board check stub (Phase 2 ships w/o it)
Email deliverability             10 %
─────────────────────────────────────────────────────────────────

Weights are configurable at runtime via LEAD_SCORING_WEIGHTS (JSON string in
config, so no redeploy needed once §3.7 PATCH endpoint exists).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.core.config import settings
from app.core.logging import get_logger
from app.db.models import Lead

logger = get_logger(__name__)

# ── Default signal weights (req §3.3) ──────────────────────────────

DEFAULT_WEIGHTS: Dict[str, float] = {
    "industry_match":    0.20,
    "company_size":      0.15,
    "website_quality":   0.15,
    "tech_stack":        0.20,
    "review_signal":     0.10,
    "hiring_intent":     0.10,
    "email_deliverable": 0.10,
}

# Services that indicate a genuine digital / tech business (not a personal
# blog, directory spam, or physical trade).
RELEVANT_SERVICE_KEYWORDS: List[str] = [
    "software", "app", "web", "mobile", "react", "node", "php", "laravel",
    "shopify", "wordpress", "ecommerce", "e-commerce", "digital", "dev",
    "saas", "cloud", "ai", "ml", "automation", "crm", "erp", "ux", "ui",
    "design", "agency", "marketing", "it ", "tech",
]

# Words that strongly suggest a non-dev business (physical trades etc.).
IRRELEVANT_SERVICE_KEYWORDS: List[str] = [
    "plumbing", "roofing", "hvac", "restaurant", "dentist", "dental",
    "lawyer", "attorney", "real estate", "realtor", "salon", "beauty",
    "landscaping", "construction", "auto repair", "locksmith",
]

# Employee-count parsing patterns → (min, max) tuples.
EMPLOYEE_RANGES: List[tuple] = [
    (r"(\d+)\s*[-–]\s*(\d+)", None),          # "10-49", "50 - 249"
    (r"(\d+)\+",              None),           # "200+"
    (r"(\d+)",                None),           # single number
]


# ── Data structures ───────────────────────────────────────────────

@dataclass
class SignalScores:
    industry_match:    float = 0.0
    company_size:      float = 0.0
    website_quality:   float = 0.0
    tech_stack:        float = 0.0  # placeholder; Phase 3 fills this
    review_signal:     float = 0.0
    hiring_intent:     float = 0.0  # placeholder; Phase 2 ships as stub
    email_deliverable: float = 0.0

    def to_dict(self) -> Dict[str, float]:
        return {
            "industry_match":    round(self.industry_match, 3),
            "company_size":      round(self.company_size, 3),
            "website_quality":   round(self.website_quality, 3),
            "tech_stack":        round(self.tech_stack, 3),
            "review_signal":     round(self.review_signal, 3),
            "hiring_intent":     round(self.hiring_intent, 3),
            "email_deliverable": round(self.email_deliverable, 3),
        }


@dataclass
class LeadScore:
    score: float                  # 0–100 composite
    tier: str                     # "high" | "medium" | "low" | "reject"
    breakdown: SignalScores
    scored_at: datetime = field(default_factory=lambda: datetime.now(tz=timezone.utc))

    @property
    def breakdown_dict(self) -> Dict[str, Any]:
        return {
            "signals": self.breakdown.to_dict(),
            "weights": _load_weights(),
            "tier": self.tier,
        }


# ── Weight loading (supports runtime PATCH later) ──────────────────

def _load_weights() -> Dict[str, float]:
    """
    Load weights from settings (JSON string) or fall back to defaults.
    Normalises so weights always sum to 1.0.
    """
    raw = (settings.LEAD_SCORING_WEIGHTS or "").strip()
    if raw:
        try:
            custom: Dict[str, float] = json.loads(raw)
            w = {k: float(v) for k, v in custom.items() if k in DEFAULT_WEIGHTS}
            if w:
                total = sum(w.values())
                if total > 0:
                    return {k: w.get(k, DEFAULT_WEIGHTS[k]) / total for k in DEFAULT_WEIGHTS}
        except (json.JSONDecodeError, TypeError, ValueError) as e:
            logger.warning("scoring_weights_parse_failed", error=str(e))
    return DEFAULT_WEIGHTS.copy()


# ── Scorer ────────────────────────────────────────────────────────

class LeadScorer:
    """
    Score a persisted Lead record and return a LeadScore.

    Usage::

        scorer = LeadScorer()
        result = await scorer.score(lead)
        # result.score  → float 0-100
        # result.tier   → "high" | "medium" | "low" | "reject"
    """

    def __init__(self) -> None:
        self.min_employees: int = settings.LEAD_TARGET_EMPLOYEE_MIN
        self.max_employees: int = settings.LEAD_TARGET_EMPLOYEE_MAX
        self.min_score: float = settings.LEAD_QUALITY_MIN_SCORE

    async def score(self, lead: Lead) -> LeadScore:
        """Compute composite quality score for one lead."""
        weights = _load_weights()
        signals = SignalScores()

        signals.industry_match    = self._score_industry_match(lead)
        signals.company_size      = self._score_company_size(lead)
        signals.website_quality   = self._score_website_quality(lead)
        signals.tech_stack        = self._score_tech_stack(lead)      # Phase 3 stub
        signals.review_signal     = self._score_review_signal(lead)
        signals.hiring_intent     = self._score_hiring_intent(lead)   # Phase 2 stub
        signals.email_deliverable = self._score_email_deliverability(lead)

        # Auto-reject: dead website or parked domain.
        # _is_dead_site covers URL-pattern matches even when website_quality > 0
        # (e.g. a valid HTTPS URL pointing to a known parking service).
        if self._is_dead_site(lead):
            return LeadScore(score=0.0, tier="reject", breakdown=signals)

        raw = (
            signals.industry_match    * weights["industry_match"]
            + signals.company_size    * weights["company_size"]
            + signals.website_quality * weights["website_quality"]
            + signals.tech_stack      * weights["tech_stack"]
            + signals.review_signal   * weights["review_signal"]
            + signals.hiring_intent   * weights["hiring_intent"]
            + signals.email_deliverable * weights["email_deliverable"]
        )
        composite = round(min(100.0, raw * 100.0), 2)
        tier = self._tier(composite)

        logger.info(
            "lead_scored",
            company=lead.company_name,
            score=composite,
            tier=tier,
        )
        return LeadScore(score=composite, tier=tier, breakdown=signals)

    # ── Signal scorers ────────────────────────────────────────────

    @staticmethod
    def _score_industry_match(lead: Lead) -> float:
        """
        0–1.  Uses services_offered, tech_specializations, and domain heuristics.
        Returns 0 if the lead is obviously in a non-tech vertical.
        """
        text_parts: List[str] = []
        for lst in (lead.services_offered, getattr(lead, "tech_specializations", None)):
            if lst:
                text_parts.extend(lst)
        text_parts.append(lead.company_name.lower())
        text_parts.append(lead.website_domain.lower())
        combined = " ".join(text_parts).lower()

        # Hard reject for physical trades
        for kw in IRRELEVANT_SERVICE_KEYWORDS:
            if kw in combined:
                return 0.0

        hits = sum(1 for kw in RELEVANT_SERVICE_KEYWORDS if kw in combined)
        if hits == 0:
            return 0.3      # Unknown — don't fully reject, but low confidence
        elif hits == 1:
            return 0.6
        elif hits <= 3:
            return 0.85
        return 1.0

    def _score_company_size(self, lead: Lead) -> float:
        """0–1.  Ideal band: LEAD_TARGET_EMPLOYEE_MIN–LEAD_TARGET_EMPLOYEE_MAX."""
        if not lead.employee_count_raw:
            return 0.4      # Unknown size → neutral

        lo, hi = self._parse_employee_range(lead.employee_count_raw)
        if lo is None:
            return 0.4

        mid = (lo + hi) / 2 if hi else lo

        if mid < self.min_employees:
            return 0.2      # Too small
        if mid > self.max_employees:
            return 0.2      # Too large
        # Within range: linear score, peak at midpoint of range
        target_mid = (self.min_employees + self.max_employees) / 2
        distance = abs(mid - target_mid) / max(target_mid - self.min_employees, 1)
        return max(0.6, 1.0 - distance * 0.4)

    @staticmethod
    def _score_website_quality(lead: Lead) -> float:
        """
        0–1.  Consults TechStackProfile (if available) for live scan signal.
        Phase 3: scan_error = no result from live fetch → lower confidence.
        """
        if not lead.website_url:
            return 0.0

        url = lead.website_url.lower()
        profile = getattr(lead, "tech_stack", None)

        if profile is not None:
            if profile.scan_error and not profile.detected_technologies:
                # Live fetch failed — site may be down or unreachable
                return 0.2
            # Successfully scanned — full credit
            return 1.0 if url.startswith("https") else 0.6

        # No scan yet — same heuristic as Phase 2
        if not url.startswith("https"):
            return 0.4
        return 0.85

    @staticmethod
    def _score_tech_stack(lead: Lead) -> float:
        """
        0–1 score derived from the TechStackProfile attached to the lead (req §3.3).

        Scoring logic (configurable interpretation per req §3.3 note):
          - Outdated stack (jQuery-only, HTTP CMS, no framework) → HIGH score (0.9)
            These companies most likely need dev work.
          - No data / scan failed → NEUTRAL (0.5)
          - Modern self-sufficient stack (React, Next.js, etc.) → LOWER score (0.3)
            They can probably build it themselves.
          - Intermediate (has CMS but also some modern tooling) → MEDIUM (0.65)

        The tech_stack relationship is loaded by the scoring task via a joined
        query, so lead.tech_stack may be None if detection hasn't run yet.
        """
        profile = getattr(lead, "tech_stack", None)
        if profile is None:
            return 0.5   # not yet scanned — neutral, same as Phase 2 stub

        if getattr(profile, "scan_error", None) and not getattr(profile, "detected_technologies", None):
            return 0.5   # scan failed — neutral

        if profile.is_outdated_signal:
            return 0.9   # outdated → strong signal they need dev work

        detected: list = profile.detected_technologies or []
        from app.modules.enrichment.tech_stack import _MODERN_FRONTEND
        has_modern = any(t in _MODERN_FRONTEND for t in detected)

        if has_modern:
            return 0.3   # modern stack → lower priority

        if profile.cms and not has_modern:
            return 0.65  # CMS without modern tooling → medium signal

        return 0.5       # nothing conclusive

    @staticmethod
    def _score_review_signal(lead: Lead) -> float:
        """0–1.  Based on review count and rating from the directory source."""
        rating: Optional[float] = lead.rating  # type: ignore[attr-defined]
        count: Optional[int] = lead.review_count  # type: ignore[attr-defined]

        if not rating and not count:
            return 0.35     # No review data → mild negative (could be spam)

        score = 0.0
        if rating is not None:
            # Scale 0-5 → 0-0.6 (ratings are the primary trust signal)
            score += min(rating / 5.0, 1.0) * 0.6
        if count is not None:
            # Log-scale: 1 review=0.1, 10=0.25, 100=0.4
            import math
            score += min(math.log10(count + 1) / 2.5, 0.4)
        return min(score, 1.0)

    @staticmethod
    def _score_hiring_intent(lead: Lead) -> float:
        """
        Phase 2 stub — job-board check is described in req §3.5 as "new" work
        beyond Phase 2 scope.  Returns 0.5 (neutral) so it neither helps nor
        hurts. Phase 3/4 replaces this with a live check.
        """
        return 0.5

    @staticmethod
    def _score_email_deliverability(lead: Lead) -> float:
        """0–1.  Reuses the existing MX-validated email_valid field."""
        if lead.primary_email is None:
            return 0.0
        if lead.email_valid is True:
            return 1.0
        if lead.email_valid is False:
            return 0.0
        return 0.5          # Not yet validated → neutral

    # ── Helpers ───────────────────────────────────────────────────

    @staticmethod
    def _is_dead_site(lead: Lead) -> bool:
        if not lead.website_url:
            return True
        url = lead.website_url.lower()
        dead_signals = ["parked", "godaddy.com/parking", "sedoparking", "hugedomains"]
        return any(s in url for s in dead_signals)

    @staticmethod
    def _parse_employee_range(raw: str) -> tuple:
        """Return (lo, hi) as ints or (None, None) if unparseable."""
        raw = raw.strip()
        # "10 - 49" or "10-49"
        m = re.search(r"(\d[\d,]*)\s*[-–]\s*(\d[\d,]*)", raw)
        if m:
            lo = int(m.group(1).replace(",", ""))
            hi = int(m.group(2).replace(",", ""))
            return lo, hi
        # "200+"
        m = re.search(r"(\d[\d,]*)\+", raw)
        if m:
            lo = int(m.group(1).replace(",", ""))
            return lo, lo * 3   # extrapolate hi
        # single number
        m = re.search(r"(\d[\d,]+)", raw)
        if m:
            n = int(m.group(1).replace(",", ""))
            return n, n
        return None, None

    @staticmethod
    def _tier(score: float) -> str:
        if score >= 75:
            return "high"
        if score >= 50:
            return "medium"
        if score >= 30:
            return "low"
        return "reject"

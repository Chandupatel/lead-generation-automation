"""
app/modules/ai_engine/classifier.py
AI-powered email reply classification with confidence scoring.
Flags low-confidence replies for human review.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.core.config import settings
from app.core.logging import get_logger
from app.core.metrics import low_confidence_classifications_total, reply_classifications_total
from app.db.models import ReplyClassificationEnum
from app.modules.ai_engine.provider import call_ai_json

logger = get_logger(__name__)

CLASSIFICATION_SYSTEM_PROMPT = """You are an email classification assistant for a B2B sales team.
Classify cold email replies into one of these exact categories:

- interested: Prospect shows genuine interest in learning more or booking a call
- not_interested: Clear rejection or "not now"
- need_info: Wants pricing, examples, or clarification before deciding
- out_of_office: Auto-reply or temporary absence message
- referral: Email forwarded to someone else or mentioning a colleague
- unsubscribe: Explicit opt-out ("remove me", "stop emailing", "unsubscribe")

Rules:
- Return ONLY valid JSON, no markdown
- Be conservative — if unsure between interested and need_info, pick need_info
- Confidence 0.0 means completely uncertain, 1.0 means completely certain
- If it's a spam filter auto-reply, classify as out_of_office"""

OBJECTION_KEYWORDS = {
    "pricing": ["expensive", "budget", "cost", "price", "rates", "afford", "cheap"],
    "trust": ["never heard", "who are you", "examples", "portfolio", "references", "proof"],
    "capacity": ["handle it", "in-house", "our own team", "internal team", "already have"],
    "timeline": ["not right now", "maybe later", "next quarter", "busy", "not yet", "future"],
    "competitor": ["already use", "working with", "current vendor", "prefer"],
}


@dataclass
class ClassificationResult:
    classification: ReplyClassificationEnum
    confidence: float
    rationale: str
    needs_human_review: bool
    detected_objections: list[str]
    is_aggressive_or_legal: bool


async def classify_reply(reply_text: str) -> ClassificationResult:
    """
    Classify an email reply using AI.
    Returns classification, confidence, and whether human review is needed.
    """
    # Quick checks before AI call
    if _is_aggressive_or_legal(reply_text):
        return ClassificationResult(
            classification=ReplyClassificationEnum.UNKNOWN,
            confidence=1.0,
            rationale="Aggressive or legal language detected",
            needs_human_review=True,
            detected_objections=[],
            is_aggressive_or_legal=True,
        )

    messages = [
        {"role": "system", "content": CLASSIFICATION_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f'Classify this email reply:\n\n"""\n{reply_text[:2000]}\n"""\n\n'
                'Return JSON: {"classification": "...", "confidence": 0.0, "rationale": "..."}'
            ),
        },
    ]

    try:
        result = await call_ai_json(messages, max_tokens=300, use_case="reply_classification")
        classification_str = result.get("classification", "unknown").lower()
        confidence = float(result.get("confidence", 0.5))
        rationale = result.get("rationale", "")

        # Map to enum
        try:
            classification = ReplyClassificationEnum(classification_str)
        except ValueError:
            classification = ReplyClassificationEnum.UNKNOWN
            confidence = 0.0

    except Exception as e:
        logger.error("classification_failed", error=str(e), reply_preview=reply_text[:200])
        classification = ReplyClassificationEnum.UNKNOWN
        confidence = 0.0
        rationale = f"Classification error: {str(e)}"

    needs_review = (
        confidence < settings.AI_CONFIDENCE_THRESHOLD
        or classification == ReplyClassificationEnum.UNKNOWN
    )

    # Track metrics
    reply_classifications_total.labels(classification=classification.value).inc()
    if needs_review:
        low_confidence_classifications_total.inc()

    objections = _detect_objections(reply_text)

    logger.info(
        "reply_classified",
        classification=classification.value,
        confidence=confidence,
        needs_review=needs_review,
    )

    return ClassificationResult(
        classification=classification,
        confidence=confidence,
        rationale=rationale,
        needs_human_review=needs_review,
        detected_objections=objections,
        is_aggressive_or_legal=False,
    )


def _detect_objections(text: str) -> list[str]:
    """Detect objection types based on keyword matching."""
    text_lower = text.lower()
    detected = []
    for objection_type, keywords in OBJECTION_KEYWORDS.items():
        if any(kw in text_lower for kw in keywords):
            detected.append(objection_type)
    return detected


def _is_aggressive_or_legal(text: str) -> bool:
    """Check for aggressive or legal-threatening language."""
    legal_keywords = [
        "lawsuit", "sue you", "legal action", "attorney", "lawyer",
        "harassment", "report you", "spam complaint", "cease and desist",
        "threatening", "police", "fdic", "ftc",
    ]
    text_lower = text.lower()
    return any(kw in text_lower for kw in legal_keywords)

"""
app/modules/ai_engine/responder.py
Generates contextual email replies based on AI classification results.
Handles objections, interest routing, and info requests.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

from app.core.config import settings
from app.core.logging import get_logger
from app.db.models import ReplyClassificationEnum
from app.modules.ai_engine.classifier import ClassificationResult
from app.modules.ai_engine.provider import call_ai

logger = get_logger(__name__)

RESPONDER_SYSTEM_PROMPT = """You are a professional B2B sales representative for FBIP, \
a white-label software development company. Write concise, natural email replies to agency leads.

FBIP Services: PHP/Laravel, React/Node.js, Shopify/WordPress, white-label development.

Rules:
- Max 120 words
- Warm, professional, peer-to-peer tone
- No generic phrases like "Thank you for your response"
- Output ONLY the reply body — no salutation, no signature
- Be direct and genuine"""


@dataclass
class GeneratedReply:
    subject: str
    body: str
    include_calendly_link: bool
    include_capability_deck: bool


async def generate_reply(
    original_reply_text: str,
    classification: ClassificationResult,
    company_name: str,
    services_offered: Optional[List[str]] = None,
    first_name: Optional[str] = None,
    country: str = "USA",
) -> Optional[GeneratedReply]:
    """
    Generate an appropriate reply based on classification.
    Returns None if no reply should be sent (e.g. OOO, unsubscribe).
    """
    name_ref = first_name or "there"
    services_str = ", ".join(services_offered) if services_offered else "digital marketing"

    cls = classification.classification

    if cls == ReplyClassificationEnum.UNSUBSCRIBE:
        # Never auto-reply to unsubscribes
        return None

    if cls == ReplyClassificationEnum.OUT_OF_OFFICE:
        # No reply needed — follow-up will be rescheduled
        return None

    if cls == ReplyClassificationEnum.NOT_INTERESTED and not classification.detected_objections:
        # Simple rejection without objections — optional brief acknowledgement
        return GeneratedReply(
            subject="Re: Development partnership",
            body=(
                f"Completely understand, {name_ref}. No worries at all.\n\n"
                "If your capacity needs ever change, you're welcome to reach out anytime.\n\n"
                "Wishing you and the team continued success!"
            ),
            include_calendly_link=False,
            include_capability_deck=False,
        )

    # Build context for AI
    context = _build_context(
        original_reply_text, cls, classification.detected_objections,
        company_name, services_str, name_ref, country
    )

    messages = [
        {"role": "system", "content": RESPONDER_SYSTEM_PROMPT},
        {"role": "user", "content": context},
    ]

    body = await call_ai(messages, max_tokens=250, temperature=0.65, use_case="reply_generation")
    body = body.strip()

    include_calendly = cls in (
        ReplyClassificationEnum.INTERESTED,
        ReplyClassificationEnum.NEED_INFO,
    )
    include_deck = cls in (
        ReplyClassificationEnum.NEED_INFO,
        ReplyClassificationEnum.NOT_INTERESTED,  # when objection present
    ) or "trust" in classification.detected_objections

    subject = _generate_subject(cls, company_name)

    return GeneratedReply(
        subject=subject,
        body=body,
        include_calendly_link=include_calendly,
        include_capability_deck=include_deck,
    )


def _build_context(
    reply_text: str,
    cls: ReplyClassificationEnum,
    objections: list[str],
    company_name: str,
    services_str: str,
    name_ref: str,
    country: str,
) -> str:
    objection_instructions = ""
    if objections:
        strategies = {
            "pricing": "Emphasize ROI and offer a small pilot project to demonstrate value.",
            "trust": "Reference a case study and offer references/portfolio examples.",
            "capacity": "Highlight overflow scenario — they keep control, we handle extra load.",
            "timeline": "Respect their timing, ask if you can follow up in 90 days.",
            "competitor": "Don't compete — position as complementary, handle their overflow.",
        }
        strategies_text = " | ".join(
            strategies[o] for o in objections if o in strategies
        )
        objection_instructions = f"\nAddress these objections: {', '.join(objections)}.\nStrategy: {strategies_text}"

    classification_instructions = {
        ReplyClassificationEnum.INTERESTED: (
            "They are interested! Write an enthusiastic but professional reply. "
            "Confirm their interest, suggest booking the 15-minute call."
        ),
        ReplyClassificationEnum.NEED_INFO: (
            "They want more information. Address their questions directly. "
            "Briefly highlight FBIP's value. Suggest a quick call to cover their questions."
        ),
        ReplyClassificationEnum.REFERRAL: (
            "They've referred someone else or CC'd a colleague. "
            "Write a warm, brief intro acknowledging the referral and offer to connect."
        ),
        ReplyClassificationEnum.NOT_INTERESTED: (
            "They're not interested but you detected objections. "
            "Address the objection briefly without being pushy."
        ),
    }.get(cls, "Write a brief, helpful reply.")

    return (
        f"Context:\n"
        f"Company: {company_name} ({country})\n"
        f"Their services: {services_str}\n"
        f"Contact: {name_ref}\n\n"
        f"Their reply:\n\"\"\"\n{reply_text[:1000]}\n\"\"\"\n\n"
        f"Task: {classification_instructions}"
        f"{objection_instructions}"
    )


def _generate_subject(cls: ReplyClassificationEnum, company_name: str) -> str:
    subjects = {
        ReplyClassificationEnum.INTERESTED: "Re: FBIP partnership",
        ReplyClassificationEnum.NEED_INFO: "Re: More on FBIP's model",
        ReplyClassificationEnum.REFERRAL: f"Re: Introduction — FBIP + {company_name[:30]}",
        ReplyClassificationEnum.NOT_INTERESTED: "Re: Noted — thanks for the reply",
    }
    return subjects.get(cls, "Re: Following up")

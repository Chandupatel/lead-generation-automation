"""
app/modules/ai_engine/personalization.py
AI-powered email body and subject line generation.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import List, Optional

from app.modules.ai_engine.provider import call_ai, call_ai_json
from app.core.logging import get_logger

logger = get_logger(__name__)

SYSTEM_PROMPT_COLD_EMAIL = """You are a professional B2B outreach copywriter working for FBIP, \
a white-label software development company. Write concise, personalized cold emails to small \
digital marketing agencies (1-20 employees) in the USA and UK.

FBIP's services:
- PHP / Laravel solutions
- React / Node.js applications  
- Shopify / WordPress development
- White-label development for agency overflow

Rules:
- Max 150 words total
- Never start with "I hope this email finds you well" or any generic opener
- Reference their specific services naturally in the opening
- One clear CTA: suggest a 15-minute call
- Professional, friendly, peer-to-peer tone
- No buzzwords, no excessive flattery
- Output ONLY the email body (no subject line, no salutation like "Hi {name}")
- Do NOT include a closing signature"""

SYSTEM_PROMPT_SUBJECT = """Generate cold email subject lines for B2B outreach from FBIP \
(a white-label development company) to digital marketing agencies.

Rules:
- Max 50 characters each
- No ALL CAPS, no excessive punctuation
- Avoid spam words: free, guarantee, 100%, winner, urgent
- Must feel natural and human-written
- Return ONLY a JSON object with key "subjects" containing an array of exactly 5 strings"""


@dataclass
class PersonalizedEmail:
    body: str
    subjects: List[str]
    selected_subject: str
    subject_variant: int  # 1-5 for A/B tracking


async def generate_cold_email(
    company_name: str,
    website_url: str,
    services_scraped: Optional[List[str]] = None,
    country: str = "USA",
    employee_count: Optional[str] = None,
    founded_year: Optional[int] = None,
    first_name: Optional[str] = None,
    tech_stack_summary: Optional[str] = None,  # req §4.7 — Phase 3 fills this
) -> PersonalizedEmail:
    """
    Generate a fully personalized cold email body + 5 subject variants.

    ``tech_stack_summary`` is an optional string produced by Phase 3 tech-stack
    detection (e.g. "WordPress site, jQuery frontend, no HTTPS").  When present
    it is injected into the AI prompt so the email can reference the prospect's
    current stack.  When absent the email falls back to generic copy — no
    behaviour change for Phase 2.
    """

    services_str = ", ".join(services_scraped) if services_scraped else "digital marketing"
    context_parts = [
        f"Company: {company_name}",
        f"Website: {website_url}",
        f"Country: {country}",
        f"Services they offer: {services_str}",
    ]
    if employee_count:
        context_parts.append(f"Team size: {employee_count}")
    if founded_year:
        context_parts.append(f"Founded: {founded_year}")
    if first_name:
        context_parts.append(f"Contact first name: {first_name}")
    if tech_stack_summary:
        context_parts.append(f"Current tech stack: {tech_stack_summary}")

    context = "\n".join(context_parts)

    # Generate email body
    body_messages = [
        {"role": "system", "content": SYSTEM_PROMPT_COLD_EMAIL},
        {
            "role": "user",
            "content": f"Write a cold email body for this prospect:\n\n{context}",
        },
    ]
    body = await call_ai(body_messages, max_tokens=300, temperature=0.75, use_case="cold_email_body")
    body = body.strip()

    # Generate subject lines
    subject_messages = [
        {"role": "system", "content": SYSTEM_PROMPT_SUBJECT},
        {
            "role": "user",
            "content": (
                f"Generate 5 subject line variants for this outreach:\n"
                f"Company: {company_name}\n"
                f"Services: {services_str}\n"
                f"Country: {country}"
            ),
        },
    ]
    try:
        subject_data = await call_ai_json(subject_messages, max_tokens=300, use_case="subject_lines")
        subjects = subject_data.get("subjects", [])[:5]
        if not subjects:
            subjects = _fallback_subjects(company_name)
    except (ValueError, KeyError):
        logger.warning("subject_generation_failed", company=company_name)
        subjects = _fallback_subjects(company_name)

    # Pad to 5 if fewer returned
    while len(subjects) < 5:
        subjects.extend(_fallback_subjects(company_name))
    subjects = subjects[:5]

    variant = random.randint(1, 5)
    return PersonalizedEmail(
        body=body,
        subjects=subjects,
        selected_subject=subjects[variant - 1],
        subject_variant=variant,
    )


async def generate_followup_email(
    company_name: str,
    country: str,
    services_scraped: Optional[List[str]] = None,
    followup_step: int = 1,
    first_name: Optional[str] = None,
) -> PersonalizedEmail:
    """Generate a contextual follow-up email for steps 1-3."""

    services_str = ", ".join(services_scraped) if services_scraped else "digital marketing"
    name_ref = first_name or "there"

    step_prompts = {
        1: (
            f"Write follow-up email #1 (Day 4) for {company_name} ({country}). "
            f"They offer {services_str}. Use a social proof angle — reference helping a similar agency. "
            f"Greeting: Hi {name_ref},\n\nMax 100 words. Body only, no signature."
        ),
        2: (
            f"Write follow-up email #2 (Day 8) for {company_name}. "
            f"Keep it brief. Remind them of FBIP's value: white-label dev, overflow projects, no contracts. "
            f"Greeting: Hi {name_ref},\n\nMax 80 words. Body only, no signature."
        ),
        3: (
            f"Write a graceful final follow-up email (Day 12) for {company_name}. "
            f"This is the last email. Be polite, leave the door open, wish them success. "
            f"Greeting: Hi {name_ref},\n\nMax 60 words. Body only, no signature."
        ),
    }

    prompt = step_prompts.get(followup_step, step_prompts[1])

    body_messages = [
        {"role": "system", "content": SYSTEM_PROMPT_COLD_EMAIL},
        {"role": "user", "content": prompt},
    ]
    body = await call_ai(body_messages, max_tokens=200, temperature=0.7, use_case=f"followup_{followup_step}")
    body = body.strip()

    subjects = await _generate_followup_subjects(company_name, followup_step)
    variant = random.randint(1, 5)

    return PersonalizedEmail(
        body=body,
        subjects=subjects,
        selected_subject=subjects[variant - 1],
        subject_variant=variant,
    )


async def _generate_followup_subjects(company_name: str, step: int) -> List[str]:
    defaults = {
        1: [
            f"Quick case study for {company_name}",
            f"How we helped similar agencies scale",
            f"Following up — worth 15 mins?",
            f"One more thought for {company_name}",
            f"Re: development capacity",
        ],
        2: [
            f"{company_name} + FBIP?",
            f"White-label dev for your team",
            f"Still worth a chat?",
            f"Capacity support for {company_name}",
            f"Quick question for {company_name}",
        ],
        3: [
            "Last note from FBIP",
            "Wrapping up",
            f"Final note for {company_name}",
            "One last thought",
            "Leaving the door open",
        ],
    }
    return defaults.get(step, defaults[1])


def _fallback_subjects(company_name: str) -> List[str]:
    return [
        f"Dev partnership for {company_name[:30]}",
        "White-label development — quick chat?",
        "Handling overflow projects for agencies",
        f"FBIP + {company_name[:25]} — a fit?",
        "15 minutes to explore a partnership?",
    ]

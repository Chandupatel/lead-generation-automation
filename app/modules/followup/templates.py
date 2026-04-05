"""
app/modules/followup/templates.py
Static follow-up email template fallbacks.
Used when AI generation fails or is disabled.
"""
from __future__ import annotations

from typing import Optional


def get_followup_subject_fallback(step: int, company_name: str) -> str:
    """Return a safe fallback subject line for each follow-up step."""
    subjects = {
        1: f"Quick case study for {company_name[:40]}",
        2: f"{company_name[:30]} + FBIP — worth a chat?",
        3: "Last note from FBIP",
    }
    return subjects.get(step, "Following up")


def get_followup_body_fallback(
    step: int,
    company_name: str,
    country: str = "USA",
    service: str = "digital marketing",
    first_name: Optional[str] = None,
) -> str:
    """Return a static follow-up email body for each step."""
    name_ref = first_name or "there"

    templates = {
        1: (
            f"Just circling back on my last note.\n\n"
            f"We recently helped a {country}-based {service} agency handle overflow "
            f"projects seamlessly — same quality, zero delays.\n\n"
            f"Would a quick 15-minute call make sense to explore if there's a fit?\n\n"
            f"Best,\nFBIP Team"
        ),
        2: (
            f"Wanted to reach out one more time.\n\n"
            f"Here's what agencies typically use us for:\n"
            f"- White-label dev for client overflow\n"
            f"- Dedicated resources (no long-term contracts)\n"
            f"- Laravel, React, Shopify, WordPress expertise\n\n"
            f"If timing isn't right, totally understand — happy to reconnect later.\n\n"
            f"Worth a quick chat?\n\nBest,\nFBIP Team"
        ),
        3: (
            f"This is my last email — I don't want to clog your inbox.\n\n"
            f"If you ever need white-label dev support in the future, "
            f"feel free to reach out anytime.\n\n"
            f"Wishing you and {company_name} continued success!\n\n"
            f"Best,\nFBIP Team"
        ),
    }
    return templates.get(step, "Following up on my previous email.")


def build_interest_response(
    company_name: str,
    first_name: Optional[str],
    calendly_url: str,
) -> tuple[str, str]:
    """
    Build subject + body for responding to an interested lead.
    Returns (subject, body).
    """
    name_ref = first_name or "there"
    subject = "Re: FBIP partnership"
    body = (
        f"Glad to hear that resonates!\n\n"
        f"I'd love to learn more about {company_name}'s current setup and where "
        f"extra dev capacity would make the biggest difference.\n\n"
        f"Here's a link to grab 15 minutes at a time that works for you:\n"
        f"{calendly_url}\n\n"
        f"Looking forward to it!"
    )
    return subject, body


def build_info_response(
    company_name: str,
    first_name: Optional[str],
    calendly_url: str,
    questions_detected: Optional[str] = None,
) -> tuple[str, str]:
    """Build subject + body for responding to a need_info lead."""
    subject = "Re: More on how FBIP works"
    body = (
        f"Great question{' — ' + questions_detected if questions_detected else ''}.\n\n"
        f"In short: FBIP acts as a silent development partner for agencies. "
        f"You brief us like you would an internal dev, we deliver under your brand, "
        f"and your client never knows we're involved.\n\n"
        f"We work on a project basis — no retainers, no minimums. "
        f"A 15-minute call is the fastest way to see if it fits {company_name}'s workflow:\n"
        f"{calendly_url}"
    )
    return subject, body

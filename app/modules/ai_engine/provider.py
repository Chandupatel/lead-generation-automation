"""
app/modules/ai_engine/provider.py
AI provider abstraction — Groq primary, OpenAI fallback.
All AI calls go through this module for consistent retry, fallback, and metrics.
"""
from __future__ import annotations

import json
import time
from typing import Any, Optional

import openai
from groq import APIError as GroqAPIError
from groq import AsyncGroq, RateLimitError as GroqRateLimitError
from openai import AsyncOpenAI
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.core.config import settings
from app.core.logging import get_logger
from app.core.metrics import (
    ai_fallback_total,
    ai_latency_histogram,
    ai_requests_total,
)

logger = get_logger(__name__)

_groq_client: Optional[AsyncGroq] = None
_openai_client: Optional[AsyncOpenAI] = None


def get_groq_client() -> AsyncGroq:
    global _groq_client
    if _groq_client is None:
        _groq_client = AsyncGroq(api_key=settings.GROQ_API_KEY)
    return _groq_client


def get_openai_client() -> AsyncOpenAI:
    global _openai_client
    if _openai_client is None:
        _openai_client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)
    return _openai_client


@retry(
    retry=retry_if_exception_type((GroqRateLimitError, GroqAPIError)),
    wait=wait_exponential(multiplier=0.5, min=0.5, max=8),
    stop=stop_after_attempt(5),
    reraise=True,
)
async def _call_groq(
    messages: list[dict[str, str]],
    max_tokens: int = 1000,
    temperature: float = 0.7,
    json_mode: bool = False,
) -> str:
    client = get_groq_client()
    kwargs: dict[str, Any] = {
        "model": settings.GROQ_MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    response = await client.chat.completions.create(**kwargs)
    return response.choices[0].message.content or ""


@retry(
    retry=retry_if_exception_type((openai.RateLimitError, openai.APIError)),
    wait=wait_exponential(multiplier=1, min=1, max=16),
    stop=stop_after_attempt(3),
    reraise=True,
)
async def _call_openai(
    messages: list[dict[str, str]],
    max_tokens: int = 1000,
    temperature: float = 0.7,
    json_mode: bool = False,
) -> str:
    client = get_openai_client()
    kwargs: dict[str, Any] = {
        "model": settings.OPENAI_FALLBACK_MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}

    response = await client.chat.completions.create(**kwargs)
    return response.choices[0].message.content or ""


async def call_ai(
    messages: list[dict[str, str]],
    max_tokens: int = 1000,
    temperature: float = 0.7,
    use_case: str = "general",
    json_mode: bool = False,
) -> str:
    """
    Primary AI call with automatic Groq → OpenAI fallback.
    Instruments Prometheus metrics for every call.
    """
    start = time.monotonic()
    provider = "groq"

    try:
        if not settings.GROQ_API_KEY:
            raise GroqAPIError("Groq API key not configured", request=None, body=None)  # type: ignore[arg-type]

        result = await _call_groq(messages, max_tokens, temperature, json_mode)
        ai_requests_total.labels(provider="groq", use_case=use_case, status="success").inc()
        return result

    except (GroqRateLimitError, GroqAPIError, Exception) as groq_err:
        logger.warning("groq_unavailable", error=str(groq_err), use_case=use_case)
        ai_requests_total.labels(provider="groq", use_case=use_case, status="failed").inc()

        if not settings.OPENAI_API_KEY:
            raise RuntimeError("Both Groq and OpenAI are unavailable") from groq_err

        provider = "openai"
        try:
            ai_fallback_total.inc()
            result = await _call_openai(messages, max_tokens, temperature, json_mode)
            ai_requests_total.labels(provider="openai", use_case=use_case, status="success").inc()
            return result
        except Exception as oai_err:
            ai_requests_total.labels(provider="openai", use_case=use_case, status="failed").inc()
            logger.error("all_ai_providers_failed", groq_error=str(groq_err), openai_error=str(oai_err))
            raise RuntimeError("All AI providers exhausted") from oai_err

    finally:
        elapsed = time.monotonic() - start
        ai_latency_histogram.labels(provider=provider).observe(elapsed)


async def call_ai_json(
    messages: list[dict[str, str]],
    max_tokens: int = 500,
    use_case: str = "json",
) -> dict[str, Any]:
    """Convenience wrapper that ensures the response is valid JSON."""
    raw = await call_ai(messages, max_tokens=max_tokens, use_case=use_case, json_mode=True, temperature=0.1)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Attempt to extract JSON from markdown fences
        import re
        match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
        if match:
            return json.loads(match.group(1))
        logger.error("ai_json_parse_failed", raw=raw[:500])
        raise ValueError(f"AI did not return valid JSON: {raw[:200]}")

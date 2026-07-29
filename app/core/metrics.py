"""
app/core/metrics.py
Prometheus metrics definitions.
Metrics are registered once — duplicate registration is guarded against
to allow test reruns without crashing (test isolation vs. global registry).
"""
from __future__ import annotations

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    Info,
    REGISTRY,
)


def _make_counter(name, description, labelnames=()):
    """Register a Counter, or return existing if already registered."""
    try:
        return Counter(name, description, labelnames)
    except ValueError:
        return REGISTRY._names_to_collectors.get(name)


def _make_gauge(name, description, labelnames=()):
    try:
        return Gauge(name, description, labelnames)
    except ValueError:
        return REGISTRY._names_to_collectors.get(name)


def _make_histogram(name, description, labelnames=(), buckets=None):
    try:
        kwargs = {"buckets": buckets} if buckets else {}
        return Histogram(name, description, labelnames, **kwargs)
    except ValueError:
        return REGISTRY._names_to_collectors.get(name)


def _make_info(name, description):
    try:
        return Info(name, description)
    except ValueError:
        return REGISTRY._names_to_collectors.get(name)


# ── Scraper Metrics ──────────────────────────────────────────────
scraper_runs_total = _make_counter(
    "fbip_scraper_runs_total",
    "Total scraper runs",
    ["platform", "status"],  # status: success | failed | blocked
)
leads_scraped_total = _make_counter(
    "fbip_leads_scraped_total",
    "Total leads scraped",
    ["platform"],
)
leads_deduplicated_total = _make_counter(
    "fbip_leads_deduplicated_total",
    "Total leads skipped as duplicates",
)
email_extraction_total = _make_counter(
    "fbip_email_extraction_total",
    "Email extraction outcomes",
    ["stage", "result"],  # stage: html|contact|footer|ai, result: found|not_found
)

# ── Email Metrics ────────────────────────────────────────────────
emails_sent_total = _make_counter(
    "fbip_emails_sent_total",
    "Total emails sent",
    ["type"],  # type: initial | followup_1 | followup_2 | followup_3
)
emails_bounced_total = _make_counter(
    "fbip_emails_bounced_total",
    "Total email bounces",
    ["bounce_type"],  # hard | soft
)
emails_opened_total = _make_counter("fbip_emails_opened_total", "Total email opens")
unsubscribes_total = _make_counter("fbip_unsubscribes_total", "Total unsubscribes")
daily_send_gauge = _make_gauge("fbip_daily_sends_today", "Emails sent today")
daily_send_limit_gauge = _make_gauge("fbip_daily_send_limit", "Daily send limit configured")

# ── AI Metrics ───────────────────────────────────────────────────
ai_requests_total = _make_counter(
    "fbip_ai_requests_total",
    "Total AI API requests",
    ["provider", "use_case", "status"],
)
ai_fallback_total = _make_counter(
    "fbip_ai_fallback_total",
    "Times OpenAI fallback was used",
)
ai_latency_histogram = _make_histogram(
    "fbip_ai_request_duration_seconds",
    "AI API request latency",
    ["provider"],
    buckets=(0.5, 1.0, 2.0, 5.0, 10.0, 30.0),
)
reply_classifications_total = _make_counter(
    "fbip_reply_classifications_total",
    "Reply classification outcomes",
    ["classification"],
)
low_confidence_classifications_total = _make_counter(
    "fbip_low_confidence_classifications_total",
    "Classifications below confidence threshold",
)

# ── Campaign Metrics ─────────────────────────────────────────────
campaigns_active_gauge = _make_gauge("fbip_campaigns_active", "Currently active campaigns")
campaigns_by_status = _make_gauge(
    "fbip_campaigns_by_status",
    "Campaigns grouped by status",
    ["status"],
)
meetings_booked_total = _make_counter("fbip_meetings_booked_total", "Total meetings booked")
meetings_canceled_total = _make_counter("fbip_meetings_canceled_total", "Total meetings canceled")

# ── System Metrics ───────────────────────────────────────────────
celery_queue_depth = _make_gauge(
    "fbip_celery_queue_depth",
    "Celery queue depth",
    ["queue_name"],
)
dlq_depth_gauge = _make_gauge("fbip_dlq_depth", "Dead letter queue depth")
api_request_duration = _make_histogram(
    "fbip_api_request_duration_seconds",
    "FastAPI request duration",
    ["method", "endpoint", "status_code"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)

app_info = _make_info("fbip_app", "Application information")
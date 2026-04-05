"""
app/core/metrics.py
Prometheus metrics definitions used across all modules.
"""
from prometheus_client import Counter, Gauge, Histogram, Info

# ── Scraper Metrics ──────────────────────────────────────────────
scraper_runs_total = Counter(
    "fbip_scraper_runs_total",
    "Total scraper runs",
    ["platform", "status"],  # status: success | failed | blocked
)
leads_scraped_total = Counter(
    "fbip_leads_scraped_total",
    "Total leads scraped",
    ["platform"],
)
leads_deduplicated_total = Counter(
    "fbip_leads_deduplicated_total",
    "Total leads skipped as duplicates",
)
email_extraction_total = Counter(
    "fbip_email_extraction_total",
    "Email extraction outcomes",
    ["stage", "result"],  # stage: html|contact|footer|ai, result: found|not_found
)

# ── Email Metrics ────────────────────────────────────────────────
emails_sent_total = Counter(
    "fbip_emails_sent_total",
    "Total emails sent",
    ["type"],  # type: initial | followup_1 | followup_2 | followup_3
)
emails_bounced_total = Counter(
    "fbip_emails_bounced_total",
    "Total email bounces",
    ["bounce_type"],  # hard | soft
)
emails_opened_total = Counter("fbip_emails_opened_total", "Total email opens")
unsubscribes_total = Counter("fbip_unsubscribes_total", "Total unsubscribes")
daily_send_gauge = Gauge("fbip_daily_sends_today", "Emails sent today")
daily_send_limit_gauge = Gauge("fbip_daily_send_limit", "Daily send limit configured")

# ── AI Metrics ───────────────────────────────────────────────────
ai_requests_total = Counter(
    "fbip_ai_requests_total",
    "Total AI API requests",
    ["provider", "use_case", "status"],
)
ai_fallback_total = Counter(
    "fbip_ai_fallback_total",
    "Times OpenAI fallback was used",
)
ai_latency_histogram = Histogram(
    "fbip_ai_request_duration_seconds",
    "AI API request latency",
    ["provider"],
    buckets=(0.5, 1.0, 2.0, 5.0, 10.0, 30.0),
)
reply_classifications_total = Counter(
    "fbip_reply_classifications_total",
    "Reply classification outcomes",
    ["classification"],
)
low_confidence_classifications_total = Counter(
    "fbip_low_confidence_classifications_total",
    "Classifications below confidence threshold",
)

# ── Campaign Metrics ─────────────────────────────────────────────
campaigns_active_gauge = Gauge("fbip_campaigns_active", "Currently active campaigns")
campaigns_by_status = Gauge(
    "fbip_campaigns_by_status",
    "Campaigns grouped by status",
    ["status"],
)
meetings_booked_total = Counter("fbip_meetings_booked_total", "Total meetings booked")
meetings_canceled_total = Counter("fbip_meetings_canceled_total", "Total meetings canceled")

# ── System Metrics ───────────────────────────────────────────────
celery_queue_depth = Gauge(
    "fbip_celery_queue_depth",
    "Celery queue depth",
    ["queue_name"],
)
dlq_depth_gauge = Gauge("fbip_dlq_depth", "Dead letter queue depth")
api_request_duration = Histogram(
    "fbip_api_request_duration_seconds",
    "FastAPI request duration",
    ["method", "endpoint", "status_code"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)

app_info = Info("fbip_app", "Application information")

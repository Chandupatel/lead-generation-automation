"""
app/workers/celery_app.py
Celery application configuration.
5 dedicated queues for clean task isolation.
"""
from celery import Celery
from celery.signals import task_failure, task_retry, worker_ready
from kombu import Exchange, Queue

from app.core.config import settings
from app.core.logging import get_logger, setup_logging

logger = get_logger(__name__)

# ── Celery App ────────────────────────────────────────────────────
celery_app = Celery(
    "fbip",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    include=[
        "app.workers.tasks.scraping_tasks",
        "app.workers.tasks.email_tasks",
        "app.workers.tasks.followup_tasks",
        "app.workers.tasks.ai_tasks",
        "app.workers.tasks.sync_tasks",
        "app.workers.tasks.scoring_tasks",
        "app.workers.tasks.enrichment_tasks",
        "app.workers.tasks.research_tasks",
    ],
)

# ── Queue Definitions ─────────────────────────────────────────────
default_exchange = Exchange("default", type="direct")

QUEUES = (
    Queue("scraping",   default_exchange, routing_key="scraping"),
    Queue("email_send", default_exchange, routing_key="email_send"),
    Queue("followup",   default_exchange, routing_key="followup"),
    Queue("ai_classify",default_exchange, routing_key="ai_classify"),
    Queue("sheets_sync",default_exchange, routing_key="sheets_sync"),
    Queue("dlq",        default_exchange, routing_key="dlq"),
    Queue("enrichment", default_exchange, routing_key="enrichment"),
)

# ── Configuration ─────────────────────────────────────────────────
celery_app.conf.update(
    # Serialization
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,

    # Queues
    task_queues=QUEUES,
    task_default_queue="email_send",
    task_default_exchange="default",
    task_default_routing_key="email_send",

    # Routing rules
    task_routes={
        "app.workers.tasks.scraping_tasks.*": {"queue": "scraping"},
        "app.workers.tasks.email_tasks.*": {"queue": "email_send"},
        "app.workers.tasks.followup_tasks.*": {"queue": "followup"},
        "app.workers.tasks.ai_tasks.*": {"queue": "ai_classify"},
        "app.workers.tasks.sync_tasks.*": {"queue": "sheets_sync"},
        "app.workers.tasks.scoring_tasks.*": {"queue": "enrichment"},
        "app.workers.tasks.enrichment_tasks.*": {"queue": "enrichment"},
        "app.workers.tasks.research_tasks.*": {"queue": "enrichment"},
    },

    # Retry / reliability
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_max_retries=3,

    # Concurrency
    worker_prefetch_multiplier=1,  # Fair distribution across workers
    task_always_eager=False,

    # Result expiry
    result_expires=3600,  # 1 hour

    # Monitoring
    worker_send_task_events=True,
    task_send_sent_event=True,

    # Email task: single-threaded to enforce rate limits
    task_annotations={
        "app.workers.tasks.email_tasks.send_initial_email_task": {
            "rate_limit": "20/d",  # Hard cap at 20/day (enforced in task too)
        },
    },
)


# ── Signal Handlers ───────────────────────────────────────────────

@worker_ready.connect
def on_worker_ready(sender=None, **kwargs):
    setup_logging()
    logger.info("celery_worker_ready", queues=list(celery_app.conf.task_queues))


@task_failure.connect
def on_task_failure(sender=None, task_id=None, exception=None, traceback=None, **kwargs):
    logger.error(
        "celery_task_failed",
        task=sender.name if sender else "unknown",
        task_id=task_id,
        error=str(exception),
    )


@task_retry.connect
def on_task_retry(sender=None, task_id=None, reason=None, **kwargs):
    logger.warning(
        "celery_task_retry",
        task=sender.name if sender else "unknown",
        task_id=task_id,
        reason=str(reason),
    )

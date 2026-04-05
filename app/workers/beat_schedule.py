"""
app/workers/beat_schedule.py
Celery Beat periodic task schedule.
All scheduled jobs defined here for visibility.
"""
from celery.schedules import crontab

from app.workers.celery_app import celery_app

celery_app.conf.beat_schedule = {
    # ── Scraper: daily at 07:00 UTC ───────────────────────────────
    "scrape-yelp-usa": {
        "task": "app.workers.tasks.scraping_tasks.run_scraper_task",
        "schedule": crontab(hour=7, minute=0),
        "args": ("yelp", "USA"),
        "options": {"queue": "scraping"},
    },
    "scrape-yelp-uk": {
        "task": "app.workers.tasks.scraping_tasks.run_scraper_task",
        "schedule": crontab(hour=7, minute=15),
        "args": ("yelp", "UK"),
        "options": {"queue": "scraping"},
    },
    "scrape-clutch-usa": {
        "task": "app.workers.tasks.scraping_tasks.run_scraper_task",
        "schedule": crontab(hour=7, minute=30),
        "args": ("clutch", "USA"),
        "options": {"queue": "scraping"},
    },
    "scrape-clutch-uk": {
        "task": "app.workers.tasks.scraping_tasks.run_scraper_task",
        "schedule": crontab(hour=7, minute=45),
        "args": ("clutch", "UK"),
        "options": {"queue": "scraping"},
    },
    "scrape-yellowpages-usa": {
        "task": "app.workers.tasks.scraping_tasks.run_scraper_task",
        "schedule": crontab(hour=8, minute=0),
        "args": ("yellowpages", "USA"),
        "options": {"queue": "scraping"},
    },

    # ── Email outreach: weekdays 09:00–11:00 UTC ──────────────────
    "send-initial-emails": {
        "task": "app.workers.tasks.email_tasks.process_initial_emails_task",
        "schedule": crontab(hour=9, minute=0, day_of_week="1-5"),
        "options": {"queue": "email_send"},
    },

    # ── Follow-up evaluation: daily 09:30 UTC ─────────────────────
    "evaluate-followups": {
        "task": "app.workers.tasks.followup_tasks.evaluate_followups_task",
        "schedule": crontab(hour=9, minute=30),
        "options": {"queue": "followup"},
    },

    # ── Inbox polling: every 10 minutes ──────────────────────────
    "poll-inbox": {
        "task": "app.workers.tasks.ai_tasks.poll_inbox_task",
        "schedule": crontab(minute="*/10"),
        "options": {"queue": "ai_classify"},
    },

    # ── Google Sheets: full nightly re-sync at 02:00 UTC ─────────
    "sheets-full-sync": {
        "task": "app.workers.tasks.sync_tasks.full_sheets_sync_task",
        "schedule": crontab(hour=2, minute=0),
        "options": {"queue": "sheets_sync"},
    },

    # ── Google Sheets: hourly stats sync ─────────────────────────
    "sheets-stats-sync": {
        "task": "app.workers.tasks.sync_tasks.sync_campaign_stats_task",
        "schedule": crontab(minute=0),
        "options": {"queue": "sheets_sync"},
    },

    # ── Daily summary: 17:00 UTC ──────────────────────────────────
    "daily-summary": {
        "task": "app.workers.tasks.sync_tasks.send_daily_summary_task",
        "schedule": crontab(hour=17, minute=0),
        "options": {"queue": "sheets_sync"},
    },

    # ── DLQ report: daily 08:00 UTC ───────────────────────────────
    "dlq-daily-report": {
        "task": "app.workers.tasks.sync_tasks.dlq_report_task",
        "schedule": crontab(hour=8, minute=0),
        "options": {"queue": "sheets_sync"},
    },
}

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

    # ── Phase 1 scrapers (req §5.5) ───────────────────────────────
    # Staggered to avoid overlapping load with the existing 07:00-08:00 block.
    #
    # ⚠️  INTENTIONALLY COMMENTED OUT. Requirements §2.10 mandates a completed
    #     ToS/robots.txt review with named human sign-off *before* a new scraper
    #     runs on the production schedule. The scrapers themselves are built and
    #     tested; uncomment each one only after its checklist is signed off.
    #
    # "scrape-goodfirms-usa": {
    #     "task": "app.workers.tasks.scraping_tasks.run_scraper_task",
    #     "schedule": crontab(hour=8, minute=15),
    #     "args": ("goodfirms", "USA"),
    #     "options": {"queue": "scraping"},
    # },
    # "scrape-goodfirms-uk": {
    #     "task": "app.workers.tasks.scraping_tasks.run_scraper_task",
    #     "schedule": crontab(hour=8, minute=30),
    #     "args": ("goodfirms", "UK"),
    #     "options": {"queue": "scraping"},
    # },
    # "scrape-topdevelopers-usa": {
    #     "task": "app.workers.tasks.scraping_tasks.run_scraper_task",
    #     "schedule": crontab(hour=8, minute=45),
    #     "args": ("topdevelopers", "USA"),
    #     "options": {"queue": "scraping"},
    # },




    # ── Phase 4 scrapers (req §5.5) ───────────────────────────────
    # ⚠️  COMMENTED OUT — requires:
    #     (a) §2.10 ToS / robots.txt sign-off (DesignRush, Sortlist), AND
    #     (b) For Sortlist EU data: completed Legitimate Interests Assessment
    #         (LIA) + GDPR disclosures in EU email templates (req §5.2).
    #
    # "scrape-designrush-usa": {
    #     "task": "app.workers.tasks.scraping_tasks.run_scraper_task",
    #     "schedule": crontab(hour=8, minute=15),   # after Phase 1 block
    #     "args": ("designrush", "USA"),
    #     "options": {"queue": "scraping"},
    # },
    # "scrape-sortlist-eu": {
    #     "task": "app.workers.tasks.scraping_tasks.run_scraper_task",
    #     "schedule": crontab(hour=8, minute=30),
    #     "args": ("sortlist", "EU"),
    #     "options": {"queue": "scraping"},
    # },
    # "scrape-sortlist-uk": {
    #     "task": "app.workers.tasks.scraping_tasks.run_scraper_task",
    #     "schedule": crontab(hour=8, minute=40),
    #     "args": ("sortlist", "UK"),
    #     "options": {"queue": "scraping"},
    # },
    # ── Tech stack detection: Phase 3 (req §5.5) ─────────────────
    # Runs after scrapers (07:00-08:45), before scoring (09:10).
    # Enqueues individual detect_tech_stack_task for every unscanned lead.
    "scan-unscanned-tech-stacks": {
        "task": "app.workers.tasks.enrichment_tasks.scan_unscanned_leads_task",
        "schedule": crontab(hour=8, minute=50),
        "options": {"queue": "enrichment"},
    },
    # ── Lead quality scoring: Phase 2 (req §5.5) ─────────────────
    # Runs after all scrapers have had time to finish (~09:00 UTC).
    # Scores any leads that arrived overnight and were not yet evaluated.
    "score-new-leads": {
        "task": "app.workers.tasks.scoring_tasks.score_new_leads_task",
        "schedule": crontab(hour=9, minute=10),
        "options": {"queue": "enrichment"},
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

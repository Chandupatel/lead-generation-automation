"""
app/core/config.py
Centralised settings via Pydantic BaseSettings.
All values can be overridden by environment variables or .env file.
"""
from __future__ import annotations

from functools import lru_cache
from typing import List, Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Application ──────────────────────────────────────────────
    APP_ENV: str = "development"
    APP_SECRET_KEY: str = "change-me"
    APP_DEBUG: bool = False
    APP_HOST: str = "0.0.0.0"
    APP_PORT: int = 8000
    ALLOWED_ORIGINS: str = "http://localhost:3000"

    @property
    def allowed_origins_list(self) -> List[str]:
        return [o.strip() for o in self.ALLOWED_ORIGINS.split(",")]

    @property
    def is_production(self) -> bool:
        return self.APP_ENV == "production"

    # ── Database ─────────────────────────────────────────────────
    DATABASE_URL: str = "postgresql+asyncpg://fbip:fbip_password@localhost:5432/fbip_db"
    DATABASE_POOL_SIZE: int = 10
    DATABASE_MAX_OVERFLOW: int = 20

    # ── Redis / Celery ───────────────────────────────────────────
    REDIS_URL: str = "redis://localhost:6379/0"
    CELERY_BROKER_URL: str = "redis://localhost:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://localhost:6379/2"

    # ── Google / Gmail ───────────────────────────────────────────
    GOOGLE_CLIENT_ID: Optional[str] = None
    GOOGLE_CLIENT_SECRET: Optional[str] = None
    GOOGLE_REDIRECT_URI: str = "http://localhost:8000/auth/google/callback"
    GMAIL_SENDER_EMAIL: str = "outreach@mail.fbip.co"
    GMAIL_SENDER_NAME: str = "FBIP Team"
    GOOGLE_SHEETS_SPREADSHEET_ID: Optional[str] = None
    GOOGLE_SERVICE_ACCOUNT_FILE: str = "credentials/google_service_account.json"

    # ── AI Providers ─────────────────────────────────────────────
    GROQ_API_KEY: Optional[str] = None
    GROQ_MODEL: str = "llama-3.1-70b-versatile"
    OPENAI_API_KEY: Optional[str] = None
    OPENAI_FALLBACK_MODEL: str = "gpt-4o-mini"
    AI_CONFIDENCE_THRESHOLD: float = 0.70

    # ── Calendly ─────────────────────────────────────────────────
    CALENDLY_API_KEY: Optional[str] = None
    CALENDLY_EVENT_TYPE_URI: Optional[str] = None
    CALENDLY_WEBHOOK_SIGNING_KEY: Optional[str] = None
    CALENDLY_BOOKING_URL: str = "https://calendly.com/fbip/discovery-call"

    # ── Slack ────────────────────────────────────────────────────
    SLACK_BOT_TOKEN: Optional[str] = None
    SLACK_SALES_CHANNEL: str = "#sales-alerts"
    SLACK_OPS_CHANNEL: str = "#ops-alerts"
    SLACK_ALERTS_CHANNEL: str = "#alerts"

    # ── Email Campaign ───────────────────────────────────────────
    EMAIL_DAILY_LIMIT: int = 20
    EMAIL_MIN_DELAY_SECONDS: int = 120
    EMAIL_MAX_DELAY_SECONDS: int = 300
    EMAIL_UNSUBSCRIBE_BASE_URL: str = "https://app.fbip.co/unsubscribe"
    FBIP_COMPANY_ADDRESS: str = "123 Business Ave, City, State 12345, USA"

    # ── Scraper ──────────────────────────────────────────────────
    SCRAPER_MAX_LEADS_PER_DAY: int = 150
    SCRAPER_MAX_PER_PLATFORM: int = 50
    PROXY_LIST: str = ""
    SCRAPER_PAGE_TIMEOUT_MS: int = 30000
    SCRAPER_MAX_PAGES: int = 5
    # robots.txt enforcement (req §5.4). Leave enabled — disabling it means
    # scraping paths the site operator has explicitly asked crawlers to skip.
    # Lead quality scoring (req §3.7)
    LEAD_QUALITY_MIN_SCORE: float = 60.0
    LEAD_TARGET_EMPLOYEE_MIN: int = 5
    LEAD_TARGET_EMPLOYEE_MAX: int = 200
    # Optional JSON override of scoring weights, e.g.:
    # '{"industry_match":0.25,"company_size":0.10,"website_quality":0.15,
    #   "tech_stack":0.20,"review_signal":0.10,"hiring_intent":0.10,"email_deliverable":0.10}'
    LEAD_SCORING_WEIGHTS: str = ""

    # Tech stack detection (req §4.8)
    TECH_STACK_SCAN_TIMEOUT_MS: int = 15000
    TECH_STACK_ENABLE_BUILTWITH_FALLBACK: bool = False
    TECH_STACK_IGNORE_SSL_ERRORS: bool = False  # PERF-002: only enable if needed for old sites
    BUILTWITH_API_KEY: Optional[str] = None    # only needed if fallback enabled

    SCRAPER_RESPECT_ROBOTS: bool = True
    # Niche directories get a slower floor than the global default (req §2.4).
    SCRAPER_SLOW_DOMAIN_MIN_DELAY_S: float = 5.0

    @property
    def proxy_list(self) -> List[str]:
        if not self.PROXY_LIST:
            return []
        return [p.strip() for p in self.PROXY_LIST.split(",") if p.strip()]

    # ── Monitoring ───────────────────────────────────────────────
    SENTRY_DSN: Optional[str] = None
    PROMETHEUS_PORT: int = 9090

    # ── JWT ──────────────────────────────────────────────────────
    JWT_SECRET_KEY: str = "change-me-jwt-secret"
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = 30

    # ── Follow-up Schedule (days) ─────────────────────────────────
    FOLLOWUP_1_DAY: int = 4
    FOLLOWUP_2_DAY: int = 8
    FOLLOWUP_3_DAY: int = 12
    FOLLOWUP_COLD_DAY: int = 13


@lru_cache
def get_settings() -> Settings:
    """Return cached settings singleton."""
    return Settings()


settings = get_settings()

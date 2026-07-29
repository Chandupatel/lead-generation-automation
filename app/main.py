"""
app/main.py
FastAPI application factory with middleware, routers, and startup/shutdown events.
"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager

import sentry_sdk
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from prometheus_client import make_asgi_app

from app.api.v1.auth import router as auth_router
from app.api.v1.campaigns import (
    admin_router,
    analytics_router,
    campaigns_router,
    scraper_router,
)
from app.api.v1.leads import router as leads_router
from app.api.v1.webhooks import router as webhooks_router
from app.core.config import settings
from app.core.logging import get_logger, setup_logging
from app.core.metrics import (
    api_request_duration,
    app_info,
    daily_send_limit_gauge,
)

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup and shutdown lifecycle."""
    # ── Startup ──────────────────────────────────────────────────
    setup_logging()
    logger.info("fbip_starting", env=settings.APP_ENV)

    # Validate secrets are not running with insecure defaults (SEC-005)
    from app.core.security import validate_secrets
    validate_secrets()

    # Set static metrics
    app_info.info({
        "version": "1.0.0",
        "env": settings.APP_ENV,
    })
    daily_send_limit_gauge.set(settings.EMAIL_DAILY_LIMIT)

    # Initialize Sentry
    if settings.SENTRY_DSN and settings.is_production:
        sentry_sdk.init(
            dsn=settings.SENTRY_DSN,
            environment=settings.APP_ENV,
            traces_sample_rate=0.1,
        )
        logger.info("sentry_initialized")

    # Install playwright browsers (first run only)
    if settings.APP_ENV != "test":
        try:
            import subprocess
            subprocess.run(
                ["playwright", "install", "chromium", "--with-deps"],
                capture_output=True, timeout=120
            )
        except Exception as e:
            logger.warning("playwright_install_skipped", error=str(e))

    logger.info("fbip_startup_complete")
    yield

    # ── Shutdown ──────────────────────────────────────────────────
    logger.info("fbip_shutting_down")


def create_app() -> FastAPI:
    app = FastAPI(
        title="FBIP Lead Generation & Outreach Automation API",
        description=(
            "AI-powered lead generation, personalized email outreach, "
            "reply classification, and meeting scheduling platform."
        ),
        version="1.0.0",
        docs_url="/docs" if not settings.is_production else None,
        redoc_url="/redoc" if not settings.is_production else None,
        openapi_url="/openapi.json" if not settings.is_production else None,
        lifespan=lifespan,
    )

    # ── Middleware ────────────────────────────────────────────────

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(GZipMiddleware, minimum_size=1000)

    # Request timing middleware
    @app.middleware("http")
    async def timing_middleware(request: Request, call_next):
        start = time.monotonic()
        response: Response = await call_next(request)
        elapsed = time.monotonic() - start

        # Strip dynamic path params for metric labels
        path = request.url.path
        for segment in path.split("/"):
            # Replace UUIDs and numeric IDs in path with {id}
            if len(segment) == 36 and segment.count("-") == 4:
                path = path.replace(segment, "{id}")
            elif segment.isdigit():
                path = path.replace(segment, "{id}")

        api_request_duration.labels(
            method=request.method,
            endpoint=path,
            status_code=str(response.status_code),
        ).observe(elapsed)

        response.headers["X-Process-Time"] = str(round(elapsed * 1000, 2))
        return response

    # ── Routers ───────────────────────────────────────────────────

    prefix = "/api/v1"

    app.include_router(auth_router, prefix=prefix)
    app.include_router(leads_router, prefix=prefix)
    app.include_router(campaigns_router, prefix=prefix)
    app.include_router(scraper_router, prefix=prefix)
    app.include_router(analytics_router, prefix=prefix)
    app.include_router(admin_router, prefix=prefix)
    app.include_router(webhooks_router)  # /webhooks/* — no v1 prefix

    # ── Prometheus metrics endpoint ───────────────────────────────
    metrics_app = make_asgi_app()
    app.mount("/metrics", metrics_app)

    # ── Root ──────────────────────────────────────────────────────
    @app.get("/", tags=["Root"])
    async def root():
        return {
            "name": "FBIP Automation API",
            "version": "1.0.0",
            "status": "running",
            "docs": "/docs",
        }

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host=settings.APP_HOST,
        port=settings.APP_PORT,
        reload=settings.APP_DEBUG,
        log_level="debug" if settings.APP_DEBUG else "info",
    )

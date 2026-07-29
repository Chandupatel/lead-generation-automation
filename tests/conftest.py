"""
tests/conftest.py
pytest fixtures shared across all test modules.
"""
from __future__ import annotations

import asyncio
import uuid
from typing import AsyncGenerator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.security import UserRole, create_access_token, hash_password
from app.db.models import Base, CampaignStatusEnum, CountryEnum, Lead, OutreachCampaign, SourcePlatformEnum, User, UserRoleEnum
from app.db.session import get_db
from app.main import create_app

# ── Test Database ─────────────────────────────────────────────────

TEST_DATABASE_URL = "postgresql+asyncpg://fbip:fbip_password@localhost:5432/fbip_test"

test_engine = create_async_engine(TEST_DATABASE_URL, echo=False)
TestSessionLocal = async_sessionmaker(
    bind=test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


@pytest_asyncio.fixture(scope="session")
async def setup_database():
    """Create all tables once per test session."""
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture
async def db(setup_database) -> AsyncGenerator[AsyncSession, None]:
    """Transaction-scoped test DB session — rolls back after each test."""
    async with test_engine.connect() as conn:
        await conn.begin()
        session = AsyncSession(bind=conn, expire_on_commit=False)
        try:
            yield session
        finally:
            await session.close()
            await conn.rollback()


# ── FastAPI Test Client ───────────────────────────────────────────

@pytest.fixture
def app(db):
    fastapi_app = create_app()
    fastapi_app.dependency_overrides[get_db] = lambda: db
    return fastapi_app


@pytest_asyncio.fixture
async def async_client(app) -> AsyncGenerator[AsyncClient, None]:
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


# ── Auth Tokens ───────────────────────────────────────────────────

@pytest.fixture
def admin_token() -> str:
    return create_access_token(subject="admin@fbip.co", role=UserRole.ADMIN)


@pytest.fixture
def manager_token() -> str:
    return create_access_token(subject="manager@fbip.co", role=UserRole.CAMPAIGN_MANAGER)


@pytest.fixture
def auth_headers(admin_token, admin_user) -> dict:
    # BUG-003 fix: ensure admin_user is in DB before using the token
    # get_current_user does a DB lookup, so the user must exist
    return {"Authorization": f"Bearer {admin_token}"}


@pytest_asyncio.fixture
async def manager_user(db: AsyncSession) -> User:
    user = User(
        email="manager@fbip.co",
        hashed_password=hash_password("supersecretpassword123"),
        full_name="FBIP Manager",
        role=UserRoleEnum.CAMPAIGN_MANAGER,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    return user


@pytest.fixture
def manager_headers(manager_token, manager_user) -> dict:
    # BUG-003 fix: ensure manager_user is in DB before using the token
    return {"Authorization": f"Bearer {manager_token}"}


# ── Database Fixtures ─────────────────────────────────────────────

@pytest_asyncio.fixture
async def admin_user(db: AsyncSession) -> User:
    user = User(
        email="admin@fbip.co",
        hashed_password=hash_password("supersecretpassword123"),
        full_name="FBIP Admin",
        role=UserRoleEnum.ADMIN,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    return user


@pytest_asyncio.fixture
async def sample_lead(db: AsyncSession) -> Lead:
    lead = Lead(
        company_name="Apex Digital Marketing",
        website_url="https://apexdigital.io",
        website_domain="apexdigital.io",
        country=CountryEnum.USA,
        primary_email="hello@apexdigital.io",
        all_emails=["hello@apexdigital.io", "contact@apexdigital.io"],
        phone="+1-555-0100",
        source_platform=SourcePlatformEnum.YELP,
        source_url="https://www.yelp.com/biz/apex-digital",
        employee_count_raw="5-10",
        founded_year=2019,
        services_offered=["SEO", "PPC", "Social Media"],
        dedup_hash="abc123hash456",
        suppressed=False,
    )
    db.add(lead)
    await db.flush()
    return lead


@pytest_asyncio.fixture
async def sample_campaign(db: AsyncSession, sample_lead: Lead) -> OutreachCampaign:
    campaign = OutreachCampaign(
        lead_id=sample_lead.id,
        status=CampaignStatusEnum.NEW,
        current_step=0,
    )
    db.add(campaign)
    await db.flush()
    return campaign


@pytest_asyncio.fixture
async def active_campaign(db: AsyncSession, sample_lead: Lead) -> OutreachCampaign:
    from datetime import datetime, timezone
    campaign = OutreachCampaign(
        lead_id=sample_lead.id,
        status=CampaignStatusEnum.AWAITING_REPLY,
        current_step=1,
        last_contacted_at=datetime.now(tz=timezone.utc),
    )
    db.add(campaign)
    await db.flush()
    return campaign


# ── Mock Fixtures ─────────────────────────────────────────────────

@pytest.fixture
def mock_groq():
    """Mock Groq API client."""
    with patch("app.modules.ai_engine.provider._call_groq") as mock:
        mock.return_value = "Mocked AI response"
        yield mock


@pytest.fixture
def mock_gmail_send():
    """Mock Gmail API send."""
    with patch("app.modules.email_agent.sender.EmailSender.send_email") as mock:
        mock.return_value = "mock_message_id_12345"
        yield mock


@pytest.fixture
def mock_redis():
    """Mock Redis client."""
    mock = AsyncMock()
    mock.get.return_value = b"0"
    mock.incr.return_value = 1
    mock.expire.return_value = True
    return mock


@pytest.fixture
def mock_playwright():
    """Mock Playwright browser."""
    with patch("playwright.async_api.async_playwright") as mock:
        yield mock

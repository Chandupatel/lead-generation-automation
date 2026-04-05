# FBIP Lead Generation & Outreach Automation System

> **Version 1.0.0** · AI-powered, end-to-end agency partner acquisition platform

An enterprise-grade automation system that scrapes digital marketing agencies from Yelp, Clutch, and YellowPages, sends personalized AI-generated cold emails, classifies replies, handles objections, and books discovery calls — with minimal human intervention.

---

## Table of Contents

- [Architecture Overview](#architecture-overview)
- [Tech Stack](#tech-stack)
- [Prerequisites](#prerequisites)
- [Quick Start (Docker)](#quick-start-docker)
- [Configuration Reference](#configuration-reference)
- [Module Guide](#module-guide)
- [API Reference](#api-reference)
- [Running Tests](#running-tests)
- [Deployment (AWS)](#deployment-aws)
- [Monitoring](#monitoring)
- [Compliance Notes](#compliance-notes)
- [Troubleshooting](#troubleshooting)

---

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│                   FBIP Automation Platform                   │
│                                                              │
│  [Scraper] ──► [PostgreSQL] ──► [Email Agent]               │
│     │               │                │                       │
│  Yelp/Clutch/YP  [Sheets Sync]  [Follow-up Agent]           │
│                               [IMAP Listener]                │
│                                     │                        │
│                              [AI Classifier]                 │
│                                     │                        │
│                         [Response Handler] ──► [Calendly]   │
│                                                              │
│  [Prometheus] ◄──────────── [All Services] ──► [Grafana]    │
└─────────────────────────────────────────────────────────────┘
```

**Data flow (14 steps):**

1. Celery Beat triggers scraper at 07:00 UTC daily
2. Playwright scrapes Yelp / Clutch / YellowPages
3. Multi-stage email extraction: HTML → Contact page → Footer → AI fallback
4. Deduplication (SHA-256 hash + fuzzy name match) + MX validation
5. Leads stored in PostgreSQL; synced to Google Sheets
6. Email Agent fetches `status=NEW` leads, generates personalized email via Groq
7. Gmail API sends at 15–20/day with 2–5 min random delays
8. Lead status → `awaiting_reply`; open-tracking pixel injected
9. IMAP listener polls inbox every 10 minutes for replies
10. AI classifier (Groq → OpenAI fallback) categorizes reply with confidence score
11. Response Handler generates contextual reply; sends Calendly booking link for interested leads
12. Follow-up Agent evaluates campaigns daily: Day 4 / 8 / 12 / 13 (cold)
13. Calendly webhook fires → meeting recorded → Slack briefing sent to sales team
14. Prometheus + Grafana monitor all steps; Slack alerts on anomalies

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| API Framework | FastAPI 0.111 + Uvicorn |
| Database | PostgreSQL 15 (async SQLAlchemy 2.0) |
| Migrations | Alembic |
| Task Queue | Celery 5 + Redis 7 |
| Scraping | Playwright (async) + BeautifulSoup4 |
| AI Primary | Groq API (Llama 3.1 70B) |
| AI Fallback | OpenAI GPT-4o-mini |
| Email Send | Gmail API (OAuth2 / Service Account) |
| Email Receive | IMAP + Gmail Push Notifications |
| Scheduling | Calendly v2 API |
| Reporting | Google Sheets API v4 |
| Monitoring | Prometheus + Grafana + Sentry |
| Auth | JWT (HS256) + RBAC |
| Containers | Docker + Docker Compose |

---

## Prerequisites

Before starting, ensure you have:

- **Docker** ≥ 24.0 and **Docker Compose** ≥ 2.20
- **Python** 3.11+ (for local development only)
- A **Google Cloud project** with Gmail API and Sheets API enabled
- A **Google Service Account** with domain-wide delegation
- A **Groq API key** (free tier sufficient for development)
- An **OpenAI API key** (fallback, optional but recommended)
- A **Calendly account** with API access (Professional plan)
- A **Slack workspace** with a Bot token (optional but recommended)

### Google Service Account Setup

1. Go to [Google Cloud Console](https://console.cloud.google.com)
2. Create a project → Enable **Gmail API**, **Google Sheets API**, **Google Calendar API**
3. Create a **Service Account** → Download JSON credentials
4. Enable **Domain-Wide Delegation** for the service account
5. In Google Workspace Admin: delegate the following OAuth scopes:
   ```
   https://www.googleapis.com/auth/gmail.send
   https://www.googleapis.com/auth/gmail.readonly
   https://www.googleapis.com/auth/gmail.modify
   https://www.googleapis.com/auth/spreadsheets
   https://www.googleapis.com/auth/calendar
   ```
6. Place the downloaded JSON at `credentials/google_service_account.json`

### Email Domain Warm-up (REQUIRED before production)

Never send cold emails from a brand-new domain without warming up first:

```
Week 1: 5 emails/day (manually, not automated)
Week 2: 10 emails/day
Week 3: 15 emails/day
Week 4: 20 emails/day → begin automated campaigns
```

Configure SPF, DKIM, and DMARC on your sending domain (`mail.fbip.co`):
```
SPF:   v=spf1 include:_spf.google.com ~all
DKIM:  (generated by Google Workspace)
DMARC: v=DMARC1; p=quarantine; rua=mailto:dmarc@fbip.co
```

---

## Quick Start (Docker)

### 1. Clone and configure

```bash
git clone https://github.com/your-org/fbip-automation.git
cd fbip-automation

# Copy and fill in your credentials
cp .env.example .env
nano .env  # Fill in all required values

# Place your Google Service Account JSON
mkdir -p credentials
cp /path/to/your/service-account.json credentials/google_service_account.json
```

### 2. Start all services

```bash
docker-compose up -d
```

This starts: PostgreSQL, Redis, FastAPI, Celery Worker, Celery Beat, Flower, Prometheus, Grafana.

### 3. Initialize the database

```bash
# Run migrations
docker-compose exec api alembic upgrade head

# Create admin user
docker-compose exec api python scripts/init_db.py
```

### 4. Verify everything is running

| Service | URL | Credentials |
|---------|-----|-------------|
| API Docs | http://localhost:8000/docs | — |
| Flower (Celery) | http://localhost:5555 | — |
| Grafana | http://localhost:3000 | admin / admin123 |
| Prometheus | http://localhost:9090 | — |

```bash
# Quick health check
curl http://localhost:8000/api/v1/admin/health
```

### 5. Get your API token

```bash
curl -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email": "admin@fbip.co", "password": "your-password"}'
```

### 6. Manually trigger a scraper run

```bash
curl -X POST http://localhost:8000/api/v1/scraper/run \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"platform": "clutch", "country": "USA"}'
```

---

## Configuration Reference

All configuration is via environment variables in `.env`. Key variables:

### Email Campaign

| Variable | Default | Description |
|----------|---------|-------------|
| `EMAIL_DAILY_LIMIT` | `20` | Max emails sent per day |
| `EMAIL_MIN_DELAY_SECONDS` | `120` | Min delay between sends |
| `EMAIL_MAX_DELAY_SECONDS` | `300` | Max delay between sends |
| `GMAIL_SENDER_EMAIL` | — | Sending email address |
| `EMAIL_UNSUBSCRIBE_BASE_URL` | — | Base URL for unsubscribe links |
| `CALENDLY_BOOKING_URL` | — | Your Calendly booking page URL |
| `FBIP_COMPANY_ADDRESS` | — | Physical address (CAN-SPAM required) |

### Scraper

| Variable | Default | Description |
|----------|---------|-------------|
| `SCRAPER_MAX_LEADS_PER_DAY` | `150` | Total daily lead cap |
| `SCRAPER_MAX_PER_PLATFORM` | `50` | Per-platform lead cap |
| `PROXY_LIST` | `""` | Comma-separated proxy URLs |
| `SCRAPER_PAGE_TIMEOUT_MS` | `30000` | Page load timeout |

### AI

| Variable | Description |
|----------|-------------|
| `GROQ_API_KEY` | Groq API key (primary AI) |
| `GROQ_MODEL` | `llama-3.1-70b-versatile` |
| `OPENAI_API_KEY` | OpenAI key (fallback) |
| `AI_CONFIDENCE_THRESHOLD` | `0.70` — below this, flag for human review |

### Follow-up Schedule

| Variable | Default | Description |
|----------|---------|-------------|
| `FOLLOWUP_1_DAY` | `4` | Days before follow-up 1 |
| `FOLLOWUP_2_DAY` | `8` | Days before follow-up 2 |
| `FOLLOWUP_3_DAY` | `12` | Days before follow-up 3 |
| `FOLLOWUP_COLD_DAY` | `13` | Days before marking cold |

---

## Module Guide

### Module 1 — Lead Generation (`app/modules/scraper/`)

- **`base.py`** — Abstract scraper with Playwright anti-detection, proxy rotation, human simulation
- **`yelp.py`** — Yelp scraper (USA/UK)
- **`clutch.py`** — Clutch.io scraper with employee count and service extraction
- **`yellowpages.py`** — YellowPages scraper using httpx + BeautifulSoup
- **`email_extractor.py`** — 4-stage pipeline: HTML → Contact page → Footer → AI
- **`lead_service.py`** — Deduplication, MX validation, PostgreSQL upsert
- **`proxy_manager.py`** — Rotating proxy pool with health checking

**Manually trigger scraping:**
```bash
curl -X POST http://localhost:8000/api/v1/scraper/run \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"platform": "all", "country": "USA"}'
```

### Module 2 — Data Storage (`app/db/`)

Two-layer architecture:
- **PostgreSQL** — source of truth (8 tables, full relational integrity)
- **Google Sheets** — 6-tab reporting layer for non-technical stakeholders

Sheets tabs: `All Leads`, `Active Campaigns`, `Interested Leads`, `Meetings Booked`, `Campaign Stats`, `Unsubscribes`

### Module 3 — Email Outreach (`app/modules/email_agent/`)

- **`sender.py`** — Gmail API with OAuth2, open-tracking pixel, CAN-SPAM footer, unsubscribe header
- **`receiver.py`** — IMAP polling + OOO detection + thread matching via `Message-ID`
- **`deliverability.py`** — Hard/soft bounce handling, suppression list management
- **`notifications.py`** — Slack alerts for meetings, escalations, daily summary

### Module 4 — Follow-up (`app/modules/followup/`)

State machine evaluates all active campaigns daily:
```
Day 0  → Initial email sent
Day 4  → Follow-up 1 (social proof angle)
Day 8  → Follow-up 2 (value reminder)
Day 12 → Follow-up 3 (graceful exit)
Day 13 → Campaign marked COLD
```

Any reply at any point halts the sequence immediately.

### Module 5 — AI Engine (`app/modules/ai_engine/`)

- **`provider.py`** — Groq primary → OpenAI fallback with tenacity retry
- **`classifier.py`** — 6-category reply classification with confidence scoring
- **`personalization.py`** — Cold email + follow-up generation with A/B subject lines
- **`responder.py`** — Objection-aware contextual reply generation

**Classification categories:** `interested`, `not_interested`, `need_info`, `out_of_office`, `referral`, `unsubscribe`

Human escalation triggers (Slack alert):
- AI confidence < 0.70
- Legal/aggressive language detected
- `referral` classification with new contact
- Lead books a meeting

### Module 6 — Meeting Scheduler (`app/modules/scheduler/`)

- **`calendly.py`** — Calendly v2 webhook parsing, meeting recording, cancel handling
- **`calendar.py`** — Google Calendar event creation with attendees

### Module 7 — Monitoring (`app/core/metrics.py`)

Prometheus metrics exported at `/metrics`:

| Metric | Type | Description |
|--------|------|-------------|
| `fbip_emails_sent_total` | Counter | Emails sent by type |
| `fbip_reply_classifications_total` | Counter | Reply counts by category |
| `fbip_ai_request_duration_seconds` | Histogram | AI latency P50/P95 |
| `fbip_daily_sends_today` | Gauge | Today's send count |
| `fbip_meetings_booked_total` | Counter | Total meetings booked |
| `fbip_leads_scraped_total` | Counter | Leads scraped by platform |

---

## API Reference

Full interactive docs at `http://localhost:8000/docs`

### Authentication

```bash
# Login
POST /api/v1/auth/login
{"email": "admin@fbip.co", "password": "..."}
→ {"access_token": "...", "refresh_token": "...", "token_type": "bearer"}

# All subsequent requests:
Authorization: Bearer <access_token>
```

### Key Endpoints

```
# Leads
GET    /api/v1/leads                    List leads (filter by country, source, email, search)
POST   /api/v1/leads                    Create lead manually
GET    /api/v1/leads/{id}               Get lead detail
PUT    /api/v1/leads/{id}/status        Update campaign status
POST   /api/v1/leads/{id}/suppress      Suppress lead (halt all outreach)
DELETE /api/v1/leads/{id}              GDPR erasure (permanent deletion)

# Campaigns
GET    /api/v1/campaigns                List all campaigns
GET    /api/v1/campaigns/{id}           Campaign detail with email thread
POST   /api/v1/campaigns/start          Trigger outreach batch
POST   /api/v1/campaigns/{id}/pause     Pause campaign
POST   /api/v1/campaigns/{id}/resume    Resume paused campaign

# Scraper
POST   /api/v1/scraper/run              Trigger scraper run
GET    /api/v1/scraper/status           Last run stats for all platforms

# Analytics
GET    /api/v1/analytics/overview       KPI summary (open rate, reply rate, etc.)
GET    /api/v1/analytics/funnel         Day-by-day funnel data (?days=30)

# Admin
GET    /api/v1/admin/dlq                List unresolved DLQ items
POST   /api/v1/admin/dlq/replay         Replay failed tasks
GET    /api/v1/admin/health             System health check

# Webhooks (no auth)
POST   /webhooks/calendly               Calendly booking events
POST   /webhooks/gmail                  Gmail Pub/Sub notifications
GET    /webhooks/unsubscribe            One-click unsubscribe
GET    /webhooks/track                  Open tracking pixel (1x1 GIF)
```

---

## Running Tests

```bash
# Install dependencies
pip install -r requirements.txt

# Run all tests with coverage
pytest

# Run only unit tests (no DB needed)
pytest tests/unit/ -v

# Run integration tests (requires running DB)
pytest tests/integration/ -v

# Run E2E pipeline tests
pytest tests/e2e/ -v

# Coverage report
pytest --cov=app --cov-report=html
open htmlcov/index.html
```

**Coverage target: ≥ 85%**

---

## Deployment (AWS)

### Recommended AWS Architecture

```
Internet → ALB → ECS Fargate (API)
                 ECS Fargate (Celery Worker)
                 ECS Fargate (Celery Beat)

RDS PostgreSQL (Multi-AZ)
ElastiCache Redis (Cluster)
S3 (logs, backups)
Secrets Manager (all credentials)
ECR (Docker images)
CloudWatch (log aggregation)
```

### Deploy Steps

1. **Push image to ECR:**
   ```bash
   aws ecr get-login-password | docker login --username AWS --password-stdin $ECR_URI
   docker build -t fbip-automation .
   docker tag fbip-automation:latest $ECR_URI/fbip-automation:latest
   docker push $ECR_URI/fbip-automation:latest
   ```

2. **Run DB migrations:**
   ```bash
   # Via ECS one-off task or bastion host
   alembic upgrade head
   ```

3. **Update ECS services:**
   ```bash
   aws ecs update-service --cluster fbip-prod --service fbip-api --force-new-deployment
   aws ecs update-service --cluster fbip-prod --service fbip-worker --force-new-deployment
   aws ecs update-service --cluster fbip-prod --service fbip-beat --force-new-deployment
   ```

The GitHub Actions CI/CD pipeline (`.github/workflows/ci-cd.yml`) automates this on merge to `main` with a manual approval gate for production.

---

## Monitoring

### Grafana Dashboards

Access at http://localhost:3000 (admin / admin123)

**Pre-configured panels:**
- Today's Send Count vs Daily Limit (gauge)
- Weekly Campaign Funnel (bar chart)
- Reply Classification Breakdown (pie)
- Scraper Status by Platform (table)
- Email Deliverability Trends (line chart)
- Celery Queue Depth (line chart)
- AI API Latency P50/P95 (histogram)

### Slack Alerts

Configure `SLACK_BOT_TOKEN` and channel names in `.env`:

| Alert | Channel | Trigger |
|-------|---------|---------|
| New meeting booked | `#sales-alerts` | Calendly webhook |
| Reply needs review | `#sales-alerts` | Low AI confidence |
| Scraper blocked | `#ops-alerts` | All platforms fail |
| Daily summary | `#ops-alerts` | 17:00 UTC daily |
| DLQ items pending | `#ops-alerts` | 08:00 UTC daily |

### Key KPI Targets

| KPI | Target |
|-----|--------|
| Email Open Rate | > 40% |
| Reply Rate | > 10% |
| Meeting Booking Rate | > 5% of sends |
| Bounce Rate | < 3% |
| Unsubscribe Rate | < 1% |
| AI Classification Accuracy | > 90% |

---

## Compliance Notes

### GDPR (UK/EU Leads)
- **Lawful basis:** Legitimate interest (B2B outreach to business contact emails)
- **Unsubscribe:** One-click link in every email, honored immediately
- **Data deletion:** `DELETE /api/v1/leads/{id}` permanently erases all data
- **Data minimization:** Only fields necessary for outreach are stored

### CAN-SPAM (USA Leads)
- Physical mailing address in every email footer (`FBIP_COMPANY_ADDRESS`)
- Subject lines are accurate and not misleading
- Opt-out honored within 10 business days (system does it instantly)
- Commercial intent is clearly identified

### Scraping Ethics
- Respects `robots.txt` on target platforms
- Rate-limited to avoid impacting target sites
- Only B2B business contact data (not personal PII)
- Raw HTML pages are never stored

---

## Troubleshooting

### Emails not sending
1. Check daily limit: `GET /api/v1/analytics/overview` → `emails_sent_total`
2. Check Flower: http://localhost:5555 → `email_send` queue
3. Check Gmail credentials: `credentials/google_service_account.json`
4. Verify `GMAIL_SENDER_EMAIL` matches the service account's delegated user

### Scraper returning 0 leads
1. Check proxy configuration in `PROXY_LIST`
2. Review Flower task results for `run_scraper_task`
3. Check `ScraperRun` records: scraper status and error messages
4. Selectors may need updating if the target site changed its HTML

### AI classification always below threshold
1. Verify `GROQ_API_KEY` is valid: check Groq dashboard for errors
2. Review `OPENAI_API_KEY` as fallback
3. Check `app/core/metrics.py` for `fbip_ai_requests_total` with `status=failed`
4. Lower `AI_CONFIDENCE_THRESHOLD` temporarily (not recommended long-term)

### Google Sheets not updating
1. Verify `GOOGLE_SHEETS_SPREADSHEET_ID` is set correctly
2. Ensure service account has **Editor** access to the spreadsheet
3. Check Flower → `sheets_sync` queue for failed tasks
4. Trigger manual sync: `POST /api/v1/admin/dlq/replay`

### Database connection errors
```bash
docker-compose exec postgres pg_isready -U fbip -d fbip_db
docker-compose logs postgres
```

---

## Project Structure

```
fbip-automation/
├── app/
│   ├── api/                    # FastAPI routes
│   │   ├── deps.py             # JWT auth, RBAC, rate limiting
│   │   ├── schemas.py          # Pydantic request/response models
│   │   └── v1/
│   │       ├── auth.py         # Login, token refresh, user management
│   │       ├── campaigns.py    # Campaigns, analytics, scraper, admin
│   │       ├── leads.py        # Lead CRUD + GDPR deletion
│   │       └── webhooks.py     # Calendly, Gmail, unsubscribe, tracking
│   ├── core/
│   │   ├── config.py           # All settings via Pydantic BaseSettings
│   │   ├── logging.py          # Structured JSON logging
│   │   ├── metrics.py          # Prometheus metric definitions
│   │   └── security.py         # JWT, RBAC, HMAC, password hashing
│   ├── db/
│   │   ├── models.py           # SQLAlchemy ORM (8 tables)
│   │   ├── session.py          # Async engine + session factory
│   │   └── migrations/         # Alembic migrations
│   ├── modules/
│   │   ├── ai_engine/          # Groq/OpenAI provider, classifier, responder
│   │   ├── email_agent/        # Sender, receiver, deliverability, Slack
│   │   ├── followup/           # State machine evaluator + templates
│   │   ├── scheduler/          # Calendly + Google Calendar
│   │   ├── scraper/            # Yelp, Clutch, YP, email extraction
│   │   └── sheets/             # Google Sheets sync + formatter
│   ├── workers/
│   │   ├── celery_app.py       # Celery configuration + 5 queues
│   │   ├── beat_schedule.py    # All periodic task schedules
│   │   └── tasks/              # scraping, email, followup, ai, sync tasks
│   └── main.py                 # FastAPI app factory + middleware
├── tests/
│   ├── conftest.py             # Fixtures: DB, client, mocks, users
│   ├── unit/                   # 5 test modules, 50+ test cases
│   ├── integration/            # API endpoint tests
│   └── e2e/                    # Full pipeline simulation
├── infrastructure/
│   ├── prometheus/             # Prometheus config
│   └── grafana/                # Dashboard provisioning
├── scripts/
│   └── init_db.py              # DB init + admin user creation
├── credentials/                # Google service account JSON (gitignored)
├── .env.example                # All environment variables documented
├── .gitignore
├── alembic.ini
├── docker-compose.yml          # Full local development stack
├── Dockerfile                  # Multi-stage production build
├── pyproject.toml              # ruff, mypy, pytest configuration
├── requirements.txt            # All pinned dependencies
└── README.md
```

---

## License

Proprietary — FBIP Internal Use Only

---

*Built to spec v2.0 · FBIP Lead Generation & Outreach Automation System*

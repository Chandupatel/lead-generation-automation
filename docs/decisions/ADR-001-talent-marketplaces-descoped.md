# ADR-001 — Toptal, Arc.dev, Gun.io: Descoped as automated scraper targets

**Status:** Accepted  
**Date:** 2026-07-27  
**Authors:** Engineering team  
**Supersedes:** None  
**Superseded by:** None

---

## Context

Phase 5 of the Lead Generation Platform Extension (requirements doc v1.0, §2.6–2.8,
§7 Rollout Plan) required a business decision on whether to build automated scrapers
for Toptal, Arc.dev, and Gun.io.

The requirements document already flagged the concern explicitly:

> "Toptal, Arc.dev, and Gun.io are talent marketplaces where developers list
> themselves for hire — they are not directories of companies looking for a dev
> vendor. Building scrapers for these three will likely yield near-zero usable
> 'company needs a dev project' leads."

The open question (§8.2) was: **Confirm whether Toptal/Arc.dev/Gun.io should be
descoped per §2.6–2.8 recommendation.**

This ADR records the answer and the reasoning.

---

## Decision

**Toptal, Arc.dev, and Gun.io are formally descoped as automated scraper targets.**

No `ToptalScraper`, `ArcDevScraper`, or `GunIoScraper` class will be built.
`SourcePlatformEnum` will not gain `TOPTAL`, `ARC_DEV`, or `GUN_IO` values for
automated scraping. Any future attempt to add these must first revisit this ADR.

---

## Rationale

### 1. Wrong side of the market

All three platforms are **supply-side talent marketplaces**:

| Platform | Primary users | What is listed |
|---|---|---|
| Toptal | Freelancers / developers | Developer profiles seeking work |
| Arc.dev | Freelancers / developers | Developer profiles seeking work |
| Gun.io | Freelancers / developers | Developer profiles seeking work |

FBIP's goal is to find **buyer-side companies** that need dev work done — companies
that could hire FBIP as a development partner. Supply-side directories list the
*competition* (other freelancers / dev shops looking for the same clients), not
potential clients.

Scraping developer profiles from these platforms would not produce outreach-worthy
leads; it would produce a list of peer developers and agencies.

### 2. Signal quality vs. cost analysis

Even if a minority of Toptal/Arc.dev listings were from companies that also buy
dev services, the signal-to-noise ratio would be far below any reasonable quality
threshold — especially compared to the already-implemented GoodFirms, TopDevelopers,
DesignRush, and Sortlist scrapers, which are explicitly buyer-side directories.

At the `LEAD_QUALITY_MIN_SCORE = 60.0` threshold, talent-marketplace leads would
almost universally fail `_score_industry_match` (services are *offered* by the
listing entity, not *needed*) and `_score_tech_stack` (modern self-built stacks
signal self-sufficiency). The scoring system would route them all to `needs_review`.

### 3. Legal and ToS risk without corresponding upside

All three platforms:
- Have clear anti-scraping clauses or restrictive ToS (Toptal, Arc.dev explicitly)
- Require authenticated accounts to see full developer/company details
- Would require bypassing login walls (prohibited by §2.1 requirements)

Taking on the legal and operational risk of scraping these platforms to generate
zero qualifying leads is not defensible.

### 4. The "case study" approach has low automation fit

§2.6 Option B — using Toptal/Arc.dev/Gun.io's **public case-study pages** to
identify client company names as warm leads — is conceptually valid but:

- Produces very low volume (tens of named clients, not hundreds)
- The named clients are often large enterprises (not in FBIP's 5–200 employee
  target band)
- Requires manual research to turn a company name into a contactable lead
- Is not a recurring/automated source — case studies are published infrequently

We implement Option B as a **manual-assist research workflow** (see
`app/modules/research/case_study_researcher.py`) that:
- Fetches and parses the public case-study pages to extract client names
- Creates `MANUAL`-sourced Lead records flagged as `warm_lead=True` for human review
- Does NOT auto-enroll these leads in the email pipeline
- Requires a human to verify and enrich each lead before outreach

This is the right scope for the actual signal these pages offer.

---

## Consequences

### Positive
- No dev time spent building scrapers that would yield zero qualifying leads
- No ToS / legal risk from scraping authenticated or semi-restricted platforms
- Engineering effort redirected to Phase 6 (BuiltWith paid fallback), which
  improves quality of leads already in the pipeline

### Negative / trade-offs
- The case-study research workflow is manual and low-volume
- If FBIP's target market shifts toward larger enterprise clients, Toptal
  case-study leads might become more relevant — this ADR should be revisited then

### Guardrails added in code
- `SourcePlatformEnum` does not contain `toptal`, `arc_dev`, or `gun_io`
- The scraper factory (`_get_scraper`) raises `ValueError` for these strings
- A test suite assertion (`test_talent_marketplaces_permanently_descoped`) will
  fail if any future code accidentally adds these enum values, serving as a
  compile-time guard against scope creep

---

## Alternatives Considered

| Alternative | Rejected because |
|---|---|
| Build full scrapers for all three | Wrong side of market; near-zero qualifying leads; ToS risk |
| Partial scraper (case study pages only) | Case study client names need manual verification; too low volume for automation ROI |
| Manual research only (no code) | Already done for existing manual leads; the case-study researcher adds just enough automation to be worth implementing |
| Wait and revisit later | The requirements doc already gave a clear recommendation; delaying the decision blocks Phase 5 completion |

---

## Review

This decision should be revisited if:
- FBIP's ideal customer profile expands to include large enterprises (>200 employees),
  making Toptal case-study clients more relevant
- Toptal, Arc.dev, or Gun.io launches a **buyer-side** directory separate from
  their developer marketplace
- The case-study researcher workflow demonstrates sufficient lead quality to
  justify further investment

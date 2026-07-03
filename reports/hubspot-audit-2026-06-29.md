# HubSpot CRM Audit Report

**Date:** 2026-06-29  
**Portal ID:** 148717273

## Executive Summary

| Dimension | Grade | Key Finding |
|-----------|-------|-------------|
| Database Size | A | 105 contacts, 91 companies, 3 deals |
| Email Deliverability | A | 0 hard bounced, 0 unsubscribed, 105 never emailed |
| Data Completeness | F | 105 miss industry, 0 miss job title |
| Engagement Health | F | 100 never engaged, 0 inactive 12m+ |
| Duplicate Analysis | A | 0 dup company domains, 0 dup emails |
| Owner Health | F | 100 unowned contacts (owners API scope-blocked) |
| List & Workflow Health | A | N/A lists, N/A active workflows |
| Deal Pipeline Health | A | 0 missing amount, 0 stale |

**Overall Grade: F**

## Priority Recommendations

1. **[MEDIUM] Enrich company name** — 105 contacts miss company name. Run `/enrich-company-name`.
   *Effort: 1 hour | Workflow + API*

2. **[MEDIUM] Enrich industry** — 105 contacts miss industry. Run `/enrich-industry`.
   *Effort: 1 hour | Workflow*

3. **[MEDIUM] Assign unowned contacts** — 100 contacts have no owner. Run `/assign-unowned-contacts`.
   *Effort: 1 hour | Workflow*

---

## Detailed Findings

### 1. Database Size

| Metric | Count |
|--------|-------|
| Total Contacts | 105 |
| Total Companies | 91 |
| Total Deals | 3 |
| Marketing Contacts | 0 |

### 2. Email Deliverability

| Metric | Count | % of Contacts |
|--------|-------|---------------|
| Hard Bounced | 0 | 0% |
| Soft Bounced | 0 | 0% |
| Global Unsubscribes | 0 | 0% |
| Never Emailed | 105 | 100% |
| Invalid Email Format | 0 | 0% |
| 3+ Bounces | 0 | 0% |

### 3. Data Completeness

**Contacts**

| Missing Field | Count | % |
|---------------|-------|---|
| email | 0 | 0% |
| company | 105 | 100% |
| industry | 105 | 100% |
| country | 105 | 100% |
| state | 105 | 100% |
| lifecyclestage | 0 | 0% |
| hubspot_owner_id | 100 | 95% |
| jobtitle | 0 | 0% |

**Companies**

| Missing Field | Count | % |
|---------------|-------|---|
| domain | 0 | 0% |
| industry | 91 | 100% |
| city | 88 | 97% |
| state | 91 | 100% |
| country | 91 | 100% |

### 4. Engagement Health

| Last Activity | Contacts | % |
|---------------|----------|---|
| Active ≤30 days | 2 | 2% |
| 31–90 days | 3 | 3% |
| 91–180 days | 0 | 0% |
| 181–365 days | 0 | 0% |
| 365+ days | 0 | 0% |
| Never engaged | 100 | 95% |

- Email open rate (90d, of 0 sent): **N/A**
- Email click rate (90d): **N/A**
- Contacts with zero page views: **105** (100%)
- Contacts with zero form submissions: **105** (100%)

### 5. Duplicate Analysis

| Type | Duplicate Records | Groups |
|------|-------------------|--------|
| Duplicate emails (contacts) | 0 | 0 |
| Shared company domains | 0 | 0 |
| Identical company names | 0 | 0 |

*Fuzzy name matching not done via API — exact matches only, flag for manual review.*

### 6. Owner Health

> Owners API returned **403** — the token lacks the `crm.objects.owners.read` scope. Active/deactivated owner counts cannot be determined, so deactivated-owner cleanup cannot be assessed. Unowned-record counts below are still reliable (read from the records themselves).

| Metric | Count |
|--------|-------|
| Active owners | N/A (scope blocked) |
| Deactivated owners | N/A (scope blocked) |
| Distinct owners referenced in records | 1 |
| Contacts on deactivated owners | N/A (scope blocked) |
| Companies on deactivated owners | N/A (scope blocked) |
| Contacts with no owner | 100 (95%) |
| Companies with no owner | 88 (97%) |

### 7. List & Workflow Health

- Lists: **N/A** (API returned 403 — scope `crm.lists.read` may be missing)
- Workflows: **N/A** (API returned 403 — scope `automation` may be missing)
- Forms: **N/A** (API returned 403 — scope `forms` may be missing)

### 8. Deal Pipeline Health

| Metric | Count | % of Deals |
|--------|-------|------------|
| Deals without amount | 0 | 0% |
| Deals without close date | 0 | 0% |
| Stale open deals (60d+) | 0 | 0% |

**Deals by stage**

| Stage | Count | Avg age (days) |
|-------|-------|----------------|
| Integrate & Configure | 1 | 12 |
| Demo Sync Engine | 1 | 12 |
| Negotiate Commission | 1 | 12 |

---

## Anybuddy Cockpit Readiness (project-specific)

> The generic grades above score standard B2B-CRM fields (`industry`, `state`, `country`) that Anybuddy does **not** use, so "Data Completeness: F" is largely a false alarm for this project. What the acquisition cockpit actually needs is below.

**Scoring inputs — well populated:**

| Field (cockpit) | Filled | % |
|-----------------|--------|---|
| sport_category | 90 | 99% |
| number_of_courts | 90 | 99% |
| current_booking_system | 90 | 99% |

**Map inputs — the real gap (blocks the "mes clubs" layer):**

| Field | Filled | % |
|-------|--------|---|
| address | 0 | 0% |
| zip (postal code) | 0 | 0% |
| city | 3 | 3% |
| native lat/long property | ABSENT | — |

→ **88 of 91 clubs have no usable address/geo at all.** With no native coordinates and almost no address, the HubSpot "mes clubs" layer cannot be plotted or BAN-geocoded as-is. Per CLAUDE.md, the fix is to match clubs to the RES dataset by name/installation and inherit RES native coordinates, or backfill address then geocode via BAN.

**Sport mix — not all racket sports:**

| Sport | Clubs |
|-------|-------|
| Squash | 17 ✅ |
| Tennis | 15 ✅ |
| Beach volley | 13 ⛔ (non-racket) |
| Basket | 13 ⛔ (non-racket) |
| Badminton | 12 ✅ |
| Padel | 11 ✅ |
| Foot 5 | 9 ⛔ (non-racket) |

→ 35 of 91 clubs are outside the 4 racket sports (CLAUDE.md scope). The cockpit's sport filter must apply to the HubSpot layer too, not just RES sourcing.

**Fill-need signal (booking system):**

| current_booking_system | Clubs |
|------------------------|-------|
| Autre | 54 |
| Aucun (papier/Excel) | 34 |
| (empty) | 1 |
| Ten'Up (FFT) | 1 |
| BalleJaune | 1 |

→ **35 clubs have no online booking system** (paper/Excel) — per the CLAUDE.md scoring rule "pas de résa en ligne = besoin max," these are the prime fill / acquisition targets.

---

## Next Steps

Run `/hubspot-implementation-plan` to generate a phased cleanup plan based on these findings.


---
*Read-only audit. No HubSpot data was created, modified, or deleted (CLAUDE.md principle #1). Source: HubSpot CRM API v3.*

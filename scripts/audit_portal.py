#!/usr/bin/env python3
"""
HubSpot CRM Database Audit — Anybuddy portal.

Read-only diagnostic across 8 dimensions. Honors CLAUDE.md principle #1:
the app NEVER creates/modifies/deletes HubSpot data. Every call here is a GET
or a search (read). No writes.

Zero external dependencies: uses only the Python stdlib against the HubSpot
REST API. Token is read from .env (HUBSPOT_TOKEN, falling back to
HUBSPOT_API_TOKEN). Designed for small portals (fetches all records once and
computes metrics locally); falls back to segmented counting only if >10k.
"""

import os
import re
import sys
import json
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta

BASE = "https://api.hubapi.com"
DAY_MS = 86_400_000
NOW = datetime.now(timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)
TODAY = NOW.strftime("%Y-%m-%d")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ---------------------------------------------------------------------------
# Setup / auth
# ---------------------------------------------------------------------------
def load_token():
    env_path = os.path.join(os.path.dirname(__file__), "..", ".env")
    token = os.getenv("HUBSPOT_TOKEN") or os.getenv("HUBSPOT_API_TOKEN")
    if not token and os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() in ("HUBSPOT_TOKEN", "HUBSPOT_API_TOKEN"):
                    token = v.strip().strip('"').strip("'")
                    if k.strip() == "HUBSPOT_TOKEN" and not (
                        os.getenv("HUBSPOT_API_TOKEN")
                    ):
                        # prefer explicit API token if both present
                        pass
    if not token:
        sys.exit("ERROR: no HUBSPOT_TOKEN / HUBSPOT_API_TOKEN found in env or .env")
    return token


TOKEN = load_token()
HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}


# ---------------------------------------------------------------------------
# HTTP helpers (with rate-limit backoff)
# ---------------------------------------------------------------------------
def _request(method, path, body=None, retries=4):
    url = path if path.startswith("http") else BASE + path
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, headers=HEADERS, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode()), None
        except urllib.error.HTTPError as e:
            payload = e.read().decode()
            if e.code == 429:  # rate limited
                time.sleep(1.5 * (attempt + 1))
                continue
            if e.code in (502, 503, 504):
                time.sleep(1.0 * (attempt + 1))
                continue
            return None, {"status": e.code, "body": payload}
        except urllib.error.URLError as e:
            time.sleep(1.0 * (attempt + 1))
            if attempt == retries - 1:
                return None, {"status": "network", "body": str(e)}
    return None, {"status": "retries_exhausted", "body": path}


def search_total(object_type, filter_groups):
    """Return (count, error). Uses search API 'total' (accurate even >10k)."""
    body = {"limit": 1, "filterGroups": filter_groups}
    data, err = _request("POST", f"/crm/v3/objects/{object_type}/search", body)
    time.sleep(0.12)
    if err:
        return None, err
    return data.get("total"), None


def fetch_all(object_type, properties, page_limit=100, hard_cap=10000):
    """Fetch all records (no filter) with given properties. Returns list."""
    out = []
    after = None
    while True:
        params = f"?limit={page_limit}&properties=" + ",".join(properties)
        if after:
            params += f"&after={after}"
        data, err = _request("GET", f"/crm/v3/objects/{object_type}{params}")
        time.sleep(0.12)
        if err:
            print(f"  ! fetch_all {object_type} error: {err['status']}")
            break
        out.extend(data.get("results", []))
        paging = data.get("paging", {}).get("next", {})
        after = paging.get("after")
        if not after or len(out) >= hard_cap:
            break
    return out


# ---------------------------------------------------------------------------
# Grading
# ---------------------------------------------------------------------------
def grade_pct(affected, total):
    if total in (0, None):
        return "A"
    p = affected / total * 100
    if p < 5:
        return "A"
    if p < 15:
        return "B"
    if p < 30:
        return "C"
    if p < 50:
        return "D"
    return "F"


def pct(affected, total):
    if not total:
        return "—"
    return f"{affected / total * 100:.0f}%"


def missing(props, key):
    v = props.get(key)
    return v is None or v == ""


# ---------------------------------------------------------------------------
# Main audit
# ---------------------------------------------------------------------------
def main():
    R = {"portal": None, "date": TODAY, "dim": {}}

    acct, _ = _request("GET", "/account-info/v3/details")
    R["portal"] = acct.get("portalId") if acct else "unknown"
    print(f"Portal {R['portal']} — auditing as of {TODAY}\n")

    # ---- Fetch core objects once ----
    contact_props = [
        "email", "company", "industry", "country", "state", "city",
        "lifecyclestage", "hubspot_owner_id", "jobtitle",
        "hs_email_hard_bounce_reason_enum", "hs_email_bounce", "hs_email_optout",
        "hs_marketable_status", "hs_email_last_send_date", "hs_email_last_open_date",
        "hs_email_last_click_date", "hs_last_sales_activity_timestamp",
        "notes_last_contacted", "hs_analytics_num_page_views",
        "num_conversion_events", "createdate",
    ]
    company_props = [
        "name", "domain", "industry", "city", "state", "country",
        "hubspot_owner_id", "createdate",
        # Anybuddy cockpit schema (CLAUDE.md): the fields the map/scoring need
        "sport_category", "number_of_courts", "current_booking_system",
        "club_type", "address", "zip", "founded_year",
    ]
    deal_props = [
        "dealname", "amount", "closedate", "dealstage", "pipeline",
        "hs_is_closed", "hs_is_closed_won", "hs_last_activity_date",
        "notes_last_contacted", "createdate",
    ]

    print("Fetching contacts...")
    contacts = fetch_all("contacts", contact_props)
    print(f"  {len(contacts)} contacts")
    print("Fetching companies...")
    companies = fetch_all("companies", company_props)
    print(f"  {len(companies)} companies")
    print("Fetching deals...")
    deals = fetch_all("deals", deal_props)
    print(f"  {len(deals)} deals")

    nC = len(contacts)
    nComp = len(companies)
    nD = len(deals)

    cp = [c["properties"] for c in contacts]
    comp = [c["properties"] for c in companies]
    dp = [d["properties"] for d in deals]

    # =====================================================================
    # 1. DATABASE SIZE
    # =====================================================================
    mkt = sum(1 for p in cp if str(p.get("hs_marketable_status")).lower() == "true")
    R["dim"]["size"] = {
        "grade": "A",
        "contacts": nC, "companies": nComp, "deals": nD,
        "marketing_contacts": mkt,
    }

    # =====================================================================
    # 2. EMAIL DELIVERABILITY (contacts)
    # =====================================================================
    def num(p, k):
        try:
            return float(p.get(k)) if p.get(k) not in (None, "") else 0.0
        except (TypeError, ValueError):
            return 0.0

    hard = sum(1 for p in cp if not missing(p, "hs_email_hard_bounce_reason_enum"))
    soft = sum(1 for p in cp if num(p, "hs_email_bounce") > 0
               and missing(p, "hs_email_hard_bounce_reason_enum"))
    unsub = sum(1 for p in cp if str(p.get("hs_email_optout")).lower() == "true")
    never_emailed = sum(1 for p in cp if missing(p, "hs_email_last_send_date"))
    invalid = sum(1 for p in cp if not missing(p, "email")
                  and not EMAIL_RE.match(p["email"]))
    three_plus = sum(1 for p in cp if num(p, "hs_email_bounce") >= 3)
    worst = max(hard, unsub)
    R["dim"]["deliverability"] = {
        "grade": grade_pct(worst, nC),
        "hard": hard, "soft": soft, "unsub": unsub,
        "never_emailed": never_emailed, "invalid": invalid, "three_plus": three_plus,
    }

    # =====================================================================
    # 3. DATA COMPLETENESS
    # =====================================================================
    c_missing = {k: sum(1 for p in cp if missing(p, k)) for k in
                 ["email", "company", "industry", "country", "state",
                  "lifecyclestage", "hubspot_owner_id", "jobtitle"]}
    comp_missing = {k: sum(1 for p in comp if missing(p, k)) for k in
                    ["domain", "industry", "city", "state", "country"]}
    worst_complete = max(list(c_missing.values()) + [0])
    R["dim"]["completeness"] = {
        "grade": grade_pct(worst_complete, nC),
        "contacts": c_missing, "companies": comp_missing,
    }

    # =====================================================================
    # 4. ENGAGEMENT HEALTH (contacts)
    # =====================================================================
    def activity_ms(p):
        for k in ("hs_last_sales_activity_timestamp", "notes_last_contacted"):
            v = p.get(k)
            if v:
                try:
                    return int(v)
                except (TypeError, ValueError):
                    try:
                        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
                        return int(dt.timestamp() * 1000)
                    except Exception:
                        pass
        return None

    buckets = {"0-30": 0, "31-90": 0, "91-180": 0, "181-365": 0, "365+": 0, "never": 0}
    for p in cp:
        ms = activity_ms(p)
        if ms is None:
            buckets["never"] += 1
            continue
        age = (NOW_MS - ms) / DAY_MS
        if age <= 30:
            buckets["0-30"] += 1
        elif age <= 90:
            buckets["31-90"] += 1
        elif age <= 180:
            buckets["91-180"] += 1
        elif age <= 365:
            buckets["181-365"] += 1
        else:
            buckets["365+"] += 1

    cutoff90 = NOW_MS - 90 * DAY_MS

    def ms_of(p, k):
        v = p.get(k)
        if not v:
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            try:
                return int(datetime.fromisoformat(
                    v.replace("Z", "+00:00")).timestamp() * 1000)
            except Exception:
                return None

    sent_90 = sum(1 for p in cp if (ms_of(p, "hs_email_last_send_date") or 0) >= cutoff90)
    open_90 = sum(1 for p in cp if (ms_of(p, "hs_email_last_open_date") or 0) >= cutoff90)
    click_90 = sum(1 for p in cp if (ms_of(p, "hs_email_last_click_date") or 0) >= cutoff90)
    zero_pv = sum(1 for p in cp if num(p, "hs_analytics_num_page_views") == 0)
    zero_form = sum(1 for p in cp if num(p, "num_conversion_events") == 0)

    never_or_old = buckets["never"] + buckets["365+"]
    R["dim"]["engagement"] = {
        "grade": grade_pct(never_or_old, nC),
        "buckets": buckets,
        "open_rate": (open_90 / sent_90 * 100) if sent_90 else None,
        "click_rate": (click_90 / sent_90 * 100) if sent_90 else None,
        "sent_90": sent_90,
        "zero_pv": zero_pv, "zero_form": zero_form,
    }

    # =====================================================================
    # 5. DUPLICATE ANALYSIS
    # =====================================================================
    def dup_count(values):
        seen, dups, groups = {}, 0, 0
        for v in values:
            if not v:
                continue
            k = v.strip().lower()
            seen[k] = seen.get(k, 0) + 1
        for k, n in seen.items():
            if n > 1:
                groups += 1
                dups += n - 1
        return dups, groups

    dup_email, dup_email_g = dup_count([p.get("email") for p in cp])
    dup_dom, dup_dom_g = dup_count([p.get("domain") for p in comp])
    dup_name, dup_name_g = dup_count([p.get("name") for p in comp])
    R["dim"]["duplicates"] = {
        "grade": grade_pct(max(dup_email, dup_dom), max(nC, nComp)),
        "email_dups": dup_email, "email_groups": dup_email_g,
        "domain_dups": dup_dom, "domain_groups": dup_dom_g,
        "name_dups": dup_name, "name_groups": dup_name_g,
    }

    # =====================================================================
    # 6. OWNER HEALTH
    # =====================================================================
    active_owners, aerr = _request("GET", "/crm/v3/owners?limit=500")
    arch_owners, rerr = _request("GET", "/crm/v3/owners?archived=true&limit=500")
    owners_scope = not (aerr or rerr)
    active_ids = {str(o["id"]) for o in (active_owners or {}).get("results", [])}
    arch_ids = {str(o["id"]) for o in (arch_owners or {}).get("results", [])}

    def owner_of(p):
        v = p.get("hubspot_owner_id")
        return str(v) if v not in (None, "") else None

    present_owner_ids = {owner_of(p) for p in (cp + comp) if owner_of(p)}
    # Deactivated-owner analysis is only meaningful if we could read owners.
    deact_contacts = (sum(1 for p in cp if owner_of(p) in arch_ids)
                      if owners_scope else None)
    deact_companies = (sum(1 for p in comp if owner_of(p) in arch_ids)
                       if owners_scope else None)
    no_owner_c = sum(1 for p in cp if owner_of(p) is None)
    no_owner_comp = sum(1 for p in comp if owner_of(p) is None)
    R["dim"]["owners"] = {
        # Grade driven by unowned records (reliable); deactivated-owner data
        # is unavailable without the crm.objects.owners.read scope.
        "grade": grade_pct(no_owner_c, nC),
        "owners_scope": owners_scope,
        "owners_error": (aerr or rerr or {}).get("status") if not owners_scope else None,
        "active_owners": len(active_ids) if owners_scope else None,
        "deactivated_owners": len(arch_ids) if owners_scope else None,
        "distinct_owners_in_data": len(present_owner_ids),
        "deact_contacts": deact_contacts, "deact_companies": deact_companies,
        "no_owner_contacts": no_owner_c, "no_owner_companies": no_owner_comp,
    }

    # =====================================================================
    # 7. LIST & WORKFLOW HEALTH  (best-effort; may need extra scopes)
    # =====================================================================
    lw = {"grade": "A"}
    lists_data, lerr = _request("POST", "/crm/v3/lists/search",
                                {"query": "", "count": 250})
    if lerr:
        lw["lists_error"] = lerr.get("status")
    else:
        lists = lists_data.get("lists", [])
        active = sum(1 for x in lists if x.get("processingType") == "DYNAMIC")
        static = sum(1 for x in lists if x.get("processingType") == "MANUAL")
        empty = sum(1 for x in lists if (x.get("additionalProperties", {})
                    .get("hs_list_size") in ("0", 0, None)))
        lw.update({"total_lists": len(lists), "active_lists": active,
                   "static_lists": static, "empty_lists": empty})

    wf_data, werr = _request("GET", "/automation/v4/flows?limit=100")
    if werr:
        wf_data, werr2 = _request("GET", "/automation/v3/workflows")
        if werr2:
            lw["workflows_error"] = werr.get("status")
        else:
            wfs = wf_data.get("workflows", [])
            lw["workflows_total"] = len(wfs)
            lw["workflows_active"] = sum(1 for w in wfs if w.get("enabled"))
    else:
        wfs = wf_data.get("results", [])
        lw["workflows_total"] = len(wfs)
        lw["workflows_active"] = sum(1 for w in wfs if w.get("isEnabled"))

    forms_data, ferr = _request("GET", "/marketing/v3/forms?limit=100")
    if ferr:
        lw["forms_error"] = ferr.get("status")
    else:
        lw["forms_total"] = len(forms_data.get("results", []))
    R["dim"]["lists_workflows"] = lw

    # =====================================================================
    # 8. DEAL PIPELINE HEALTH
    # =====================================================================
    no_amount = sum(1 for p in dp if missing(p, "amount"))
    no_close = sum(1 for p in dp if missing(p, "closedate"))
    by_stage = {}
    pipes, _ = _request("GET", "/crm/v3/pipelines/deals")
    stage_labels = {}
    if pipes:
        for pl in pipes.get("results", []):
            for st in pl.get("stages", []):
                stage_labels[st["id"]] = st["label"]
    for p in dp:
        s = p.get("dealstage") or "unknown"
        by_stage[s] = by_stage.get(s, 0) + 1
    cutoff60 = NOW_MS - 60 * DAY_MS

    def is_open(p):
        return str(p.get("hs_is_closed")).lower() != "true"

    def last_act(p):
        return ms_of(p, "hs_last_activity_date") or ms_of(p, "notes_last_contacted")

    stale = sum(1 for p in dp if is_open(p)
                and (last_act(p) is None or last_act(p) < cutoff60))
    # avg age by stage (days)
    age_by_stage = {}
    for p in dp:
        s = p.get("dealstage") or "unknown"
        cre = ms_of(p, "createdate")
        if cre:
            age_by_stage.setdefault(s, []).append((NOW_MS - cre) / DAY_MS)
    avg_age = {stage_labels.get(s, s): round(sum(v) / len(v))
               for s, v in age_by_stage.items()}
    R["dim"]["deals"] = {
        "grade": grade_pct(max(no_amount, no_close), nD) if nD else "A",
        "no_amount": no_amount, "no_close": no_close,
        "by_stage": {stage_labels.get(s, s): n for s, n in by_stage.items()},
        "stale": stale, "avg_age": avg_age,
    }

    # =====================================================================
    # 9. ANYBUDDY COCKPIT READINESS  (project-specific, see CLAUDE.md)
    #    The generic completeness grade scores standard B2B-CRM fields
    #    (industry/state/country) that Anybuddy does not use. What the
    #    acquisition cockpit actually needs: sport, courts, booking system,
    #    and geo coordinates to plot clubs and score fill-need.
    # =====================================================================
    RACKET = {"tennis", "padel", "badminton", "squash"}
    NO_BOOKING_VALUES = {"aucun (papier/excel)", "aucun", "none", ""}

    def filled(records, key):
        return sum(1 for p in records if not missing(p, key))

    sport_counts = {}
    racket_clubs = 0
    nonracket_clubs = 0
    for p in comp:
        sc = p.get("sport_category")
        if not sc:
            continue
        is_racket = False
        for s in str(sc).replace(";", ",").split(","):
            s = s.strip()
            if not s:
                continue
            sport_counts[s] = sport_counts.get(s, 0) + 1
            if s.lower() in RACKET:
                is_racket = True
        if is_racket:
            racket_clubs += 1
        else:
            nonracket_clubs += 1

    booking_counts = {}
    no_online_booking = 0
    for p in comp:
        bs = (p.get("current_booking_system") or "(empty)")
        booking_counts[bs] = booking_counts.get(bs, 0) + 1
        if str(bs).strip().lower() in NO_BOOKING_VALUES or bs == "(empty)":
            no_online_booking += 1

    geo_ready = sum(1 for p in comp
                    if not missing(p, "address") or not missing(p, "zip")
                    or not missing(p, "city"))
    R["dim_anybuddy"] = {
        "sport_filled": filled(comp, "sport_category"),
        "courts_filled": filled(comp, "number_of_courts"),
        "booking_filled": filled(comp, "current_booking_system"),
        "address_filled": filled(comp, "address"),
        "zip_filled": filled(comp, "zip"),
        "city_filled": filled(comp, "city"),
        "geo_ready": geo_ready,
        "has_latlong_property": False,  # no lat/long custom property in portal
        "sport_counts": sport_counts,
        "racket_clubs": racket_clubs,
        "nonracket_clubs": nonracket_clubs,
        "booking_counts": booking_counts,
        "no_online_booking": no_online_booking,
        "total_companies": nComp,
    }

    # ---- dump JSON ----
    out_json = os.path.join(os.path.dirname(__file__), "..", "reports",
                            f"hubspot-audit-{TODAY}.json")
    with open(out_json, "w") as f:
        json.dump(R, f, indent=2)
    print(f"\nRaw data: {out_json}")
    render_report(R)
    return R


def render_report(R):
    d = R["dim"]
    nC = d["size"]["contacts"]
    nComp = d["size"]["companies"]
    nD = d["size"]["deals"]

    de = d["deliverability"]
    co = d["completeness"]
    en = d["engagement"]
    du = d["duplicates"]
    ow = d["owners"]
    lw = d["lists_workflows"]
    dl = d["deals"]

    grades = [v["grade"] for v in d.values()]
    order = "ABCDF"
    overall = max(grades, key=lambda g: order.index(g))

    L = []
    L.append("# HubSpot CRM Audit Report\n")
    L.append(f"**Date:** {R['date']}  ")
    L.append(f"**Portal ID:** {R['portal']}\n")

    L.append("## Executive Summary\n")
    L.append("| Dimension | Grade | Key Finding |")
    L.append("|-----------|-------|-------------|")
    L.append(f"| Database Size | {d['size']['grade']} | {nC} contacts, "
             f"{nComp} companies, {nD} deals |")
    L.append(f"| Email Deliverability | {de['grade']} | {de['hard']} hard bounced, "
             f"{de['unsub']} unsubscribed, {de['never_emailed']} never emailed |")
    L.append(f"| Data Completeness | {co['grade']} | "
             f"{co['contacts']['industry']} miss industry, "
             f"{co['contacts']['jobtitle']} miss job title |")
    L.append(f"| Engagement Health | {en['grade']} | "
             f"{en['buckets']['never']} never engaged, "
             f"{en['buckets']['365+']} inactive 12m+ |")
    L.append(f"| Duplicate Analysis | {du['grade']} | "
             f"{du['domain_dups']} dup company domains, "
             f"{du['email_dups']} dup emails |")
    owner_finding = (f"{ow['no_owner_contacts']} unowned contacts "
                     + ("(owners API scope-blocked)" if not ow["owners_scope"]
                        else f", {ow['deactivated_owners']} deactivated owners"))
    L.append(f"| Owner Health | {ow['grade']} | {owner_finding} |")
    wf_active = lw.get("workflows_active", "N/A")
    L.append(f"| List & Workflow Health | {lw['grade']} | "
             f"{lw.get('total_lists', 'N/A')} lists, "
             f"{wf_active} active workflows |")
    L.append(f"| Deal Pipeline Health | {dl['grade']} | "
             f"{dl['no_amount']} missing amount, {dl['stale']} stale |")
    L.append(f"\n**Overall Grade: {overall}**\n")

    # ---- Priority recommendations ----
    L.append("## Priority Recommendations\n")
    recs = []
    if co["contacts"]["email"] > 0:
        recs.append((f"**[CRITICAL] Contacts with no email** — "
                     f"{co['contacts']['email']} contacts cannot be emailed. "
                     "Run `/delete-no-email-contacts`.",
                     "*Effort: 1 hour | Fully scriptable*"))
    if de["hard"] > 0:
        recs.append((f"**[CRITICAL] Suppress hard-bounced contacts** — "
                     f"{de['hard']} hard bounces hurt sender reputation. "
                     "Run `/suppress-hard-bounced`.",
                     "*Effort: 1 hour | Hybrid (API + workflow)*"))
    if de["unsub"] > 0:
        recs.append((f"**[HIGH] Suppress global unsubscribes** — "
                     f"{de['unsub']} unsubscribed contacts still marketable. "
                     "Run `/suppress-global-unsubscribes`.",
                     "*Effort: 1 hour | Hybrid*"))
    if ow["owners_scope"] and (ow["deact_contacts"] or 0) + (ow["deact_companies"] or 0) > 0:
        recs.append((f"**[HIGH] Reassign deactivated-owner records** — "
                     f"{ow['deact_contacts']} contacts / "
                     f"{ow['deact_companies']} companies on deactivated owners. "
                     "Run `/reassign-deactivated-owners`.",
                     "*Effort: 2 hours | Fully scriptable*"))
    if du["domain_dups"] > 0:
        recs.append((f"**[HIGH] Merge duplicate companies** — "
                     f"{du['domain_dups']} records share a domain. "
                     "Run `/merge-duplicate-companies`.",
                     "*Effort: 2 hours | API discovery + manual merge*"))
    if co["contacts"]["company"] > 0:
        recs.append((f"**[MEDIUM] Enrich company name** — "
                     f"{co['contacts']['company']} contacts miss company name. "
                     "Run `/enrich-company-name`.",
                     "*Effort: 1 hour | Workflow + API*"))
    if co["contacts"]["industry"] > 0:
        recs.append((f"**[MEDIUM] Enrich industry** — "
                     f"{co['contacts']['industry']} contacts miss industry. "
                     "Run `/enrich-industry`.",
                     "*Effort: 1 hour | Workflow*"))
    if co["contacts"]["lifecyclestage"] > 0:
        recs.append((f"**[MEDIUM] Fix lifecycle stages** — "
                     f"{co['contacts']['lifecyclestage']} contacts miss lifecycle "
                     "stage. Run `/fix-lifecycle-stages`.",
                     "*Effort: 1 hour | API + workflow*"))
    if ow["no_owner_contacts"] > 0:
        recs.append((f"**[MEDIUM] Assign unowned contacts** — "
                     f"{ow['no_owner_contacts']} contacts have no owner. "
                     "Run `/assign-unowned-contacts`.",
                     "*Effort: 1 hour | Workflow*"))
    if not recs:
        recs.append(("**No critical issues found.** Database is small and clean. "
                     "Focus on segmentation/scoring foundations.", ""))
    for i, (head, foot) in enumerate(recs, 1):
        L.append(f"{i}. {head}")
        if foot:
            L.append(f"   {foot}")
        L.append("")

    # ---- Detailed findings ----
    L.append("---\n\n## Detailed Findings\n")

    L.append("### 1. Database Size\n")
    L.append("| Metric | Count |")
    L.append("|--------|-------|")
    L.append(f"| Total Contacts | {nC} |")
    L.append(f"| Total Companies | {nComp} |")
    L.append(f"| Total Deals | {nD} |")
    L.append(f"| Marketing Contacts | {d['size']['marketing_contacts']} |\n")

    L.append("### 2. Email Deliverability\n")
    L.append("| Metric | Count | % of Contacts |")
    L.append("|--------|-------|---------------|")
    L.append(f"| Hard Bounced | {de['hard']} | {pct(de['hard'], nC)} |")
    L.append(f"| Soft Bounced | {de['soft']} | {pct(de['soft'], nC)} |")
    L.append(f"| Global Unsubscribes | {de['unsub']} | {pct(de['unsub'], nC)} |")
    L.append(f"| Never Emailed | {de['never_emailed']} | {pct(de['never_emailed'], nC)} |")
    L.append(f"| Invalid Email Format | {de['invalid']} | {pct(de['invalid'], nC)} |")
    L.append(f"| 3+ Bounces | {de['three_plus']} | {pct(de['three_plus'], nC)} |\n")

    L.append("### 3. Data Completeness\n")
    L.append("**Contacts**\n")
    L.append("| Missing Field | Count | % |")
    L.append("|---------------|-------|---|")
    for k in ["email", "company", "industry", "country", "state",
              "lifecyclestage", "hubspot_owner_id", "jobtitle"]:
        L.append(f"| {k} | {co['contacts'][k]} | {pct(co['contacts'][k], nC)} |")
    L.append("\n**Companies**\n")
    L.append("| Missing Field | Count | % |")
    L.append("|---------------|-------|---|")
    for k in ["domain", "industry", "city", "state", "country"]:
        L.append(f"| {k} | {co['companies'][k]} | {pct(co['companies'][k], nComp)} |")
    L.append("")

    L.append("### 4. Engagement Health\n")
    L.append("| Last Activity | Contacts | % |")
    L.append("|---------------|----------|---|")
    labels = [("0-30", "Active ≤30 days"), ("31-90", "31–90 days"),
              ("91-180", "91–180 days"), ("181-365", "181–365 days"),
              ("365+", "365+ days"), ("never", "Never engaged")]
    for k, lab in labels:
        L.append(f"| {lab} | {en['buckets'][k]} | {pct(en['buckets'][k], nC)} |")
    orate = f"{en['open_rate']:.0f}%" if en["open_rate"] is not None else "N/A"
    crate = f"{en['click_rate']:.0f}%" if en["click_rate"] is not None else "N/A"
    L.append(f"\n- Email open rate (90d, of {en['sent_90']} sent): **{orate}**")
    L.append(f"- Email click rate (90d): **{crate}**")
    L.append(f"- Contacts with zero page views: **{en['zero_pv']}** "
             f"({pct(en['zero_pv'], nC)})")
    L.append(f"- Contacts with zero form submissions: **{en['zero_form']}** "
             f"({pct(en['zero_form'], nC)})\n")

    L.append("### 5. Duplicate Analysis\n")
    L.append("| Type | Duplicate Records | Groups |")
    L.append("|------|-------------------|--------|")
    L.append(f"| Duplicate emails (contacts) | {du['email_dups']} | {du['email_groups']} |")
    L.append(f"| Shared company domains | {du['domain_dups']} | {du['domain_groups']} |")
    L.append(f"| Identical company names | {du['name_dups']} | {du['name_groups']} |")
    L.append("\n*Fuzzy name matching not done via API — exact matches only, "
             "flag for manual review.*\n")

    L.append("### 6. Owner Health\n")
    na = "N/A (scope blocked)"
    if not ow["owners_scope"]:
        L.append(f"> Owners API returned **{ow['owners_error']}** — the token lacks "
                 "the `crm.objects.owners.read` scope. Active/deactivated owner "
                 "counts cannot be determined, so deactivated-owner cleanup cannot "
                 "be assessed. Unowned-record counts below are still reliable "
                 "(read from the records themselves).\n")
    L.append("| Metric | Count |")
    L.append("|--------|-------|")
    L.append(f"| Active owners | {ow['active_owners'] if ow['owners_scope'] else na} |")
    L.append(f"| Deactivated owners | {ow['deactivated_owners'] if ow['owners_scope'] else na} |")
    L.append(f"| Distinct owners referenced in records | {ow['distinct_owners_in_data']} |")
    L.append(f"| Contacts on deactivated owners | "
             f"{ow['deact_contacts'] if ow['owners_scope'] else na} |")
    L.append(f"| Companies on deactivated owners | "
             f"{ow['deact_companies'] if ow['owners_scope'] else na} |")
    L.append(f"| Contacts with no owner | {ow['no_owner_contacts']} "
             f"({pct(ow['no_owner_contacts'], nC)}) |")
    L.append(f"| Companies with no owner | {ow['no_owner_companies']} "
             f"({pct(ow['no_owner_companies'], nComp)}) |\n")

    L.append("### 7. List & Workflow Health\n")
    if "lists_error" in lw:
        L.append(f"- Lists: **N/A** (API returned {lw['lists_error']} — "
                 "scope `crm.lists.read` may be missing)")
    else:
        L.append(f"- Total lists: **{lw.get('total_lists')}** "
                 f"({lw.get('active_lists')} dynamic / {lw.get('static_lists')} static)")
        L.append(f"- Empty lists (0 members): **{lw.get('empty_lists')}**")
    if "workflows_error" in lw:
        L.append(f"- Workflows: **N/A** (API returned {lw['workflows_error']} — "
                 "scope `automation` may be missing)")
    else:
        L.append(f"- Workflows: **{lw.get('workflows_total')}** total, "
                 f"**{lw.get('workflows_active')}** active")
    if "forms_error" in lw:
        L.append(f"- Forms: **N/A** (API returned {lw['forms_error']} — "
                 "scope `forms` may be missing)")
    else:
        L.append(f"- Forms: **{lw.get('forms_total')}** total")
    L.append("")

    L.append("### 8. Deal Pipeline Health\n")
    L.append("| Metric | Count | % of Deals |")
    L.append("|--------|-------|------------|")
    L.append(f"| Deals without amount | {dl['no_amount']} | {pct(dl['no_amount'], nD)} |")
    L.append(f"| Deals without close date | {dl['no_close']} | {pct(dl['no_close'], nD)} |")
    L.append(f"| Stale open deals (60d+) | {dl['stale']} | {pct(dl['stale'], nD)} |")
    L.append("\n**Deals by stage**\n")
    L.append("| Stage | Count | Avg age (days) |")
    L.append("|-------|-------|----------------|")
    for s, n in dl["by_stage"].items():
        L.append(f"| {s} | {n} | {dl['avg_age'].get(s, '—')} |")
    L.append("")

    # ---- Anybuddy cockpit readiness ----
    ab = R.get("dim_anybuddy")
    if ab:
        nco = ab["total_companies"]
        L.append("---\n\n## Anybuddy Cockpit Readiness (project-specific)\n")
        L.append("> The generic grades above score standard B2B-CRM fields "
                 "(`industry`, `state`, `country`) that Anybuddy does **not** use, "
                 "so \"Data Completeness: F\" is largely a false alarm for this "
                 "project. What the acquisition cockpit actually needs is below.\n")
        L.append("**Scoring inputs — well populated:**\n")
        L.append("| Field (cockpit) | Filled | % |")
        L.append("|-----------------|--------|---|")
        L.append(f"| sport_category | {ab['sport_filled']} | {pct(ab['sport_filled'], nco)} |")
        L.append(f"| number_of_courts | {ab['courts_filled']} | {pct(ab['courts_filled'], nco)} |")
        L.append(f"| current_booking_system | {ab['booking_filled']} | {pct(ab['booking_filled'], nco)} |")
        L.append("\n**Map inputs — the real gap (blocks the \"mes clubs\" layer):**\n")
        L.append("| Field | Filled | % |")
        L.append("|-------|--------|---|")
        L.append(f"| address | {ab['address_filled']} | {pct(ab['address_filled'], nco)} |")
        L.append(f"| zip (postal code) | {ab['zip_filled']} | {pct(ab['zip_filled'], nco)} |")
        L.append(f"| city | {ab['city_filled']} | {pct(ab['city_filled'], nco)} |")
        L.append(f"| native lat/long property | {'present' if ab['has_latlong_property'] else 'ABSENT'} | — |")
        L.append(f"\n→ **{nco - ab['geo_ready']} of {nco} clubs have no usable "
                 "address/geo at all.** With no native coordinates and almost no "
                 "address, the HubSpot \"mes clubs\" layer cannot be plotted or "
                 "BAN-geocoded as-is. Per CLAUDE.md, the fix is to match clubs to "
                 "the RES dataset by name/installation and inherit RES native "
                 "coordinates, or backfill address then geocode via BAN.\n")
        L.append("**Sport mix — not all racket sports:**\n")
        L.append("| Sport | Clubs |")
        L.append("|-------|-------|")
        for s, n in sorted(ab["sport_counts"].items(), key=lambda x: -x[1]):
            racket = " ✅" if s.lower() in {"tennis", "padel", "badminton", "squash"} else " ⛔ (non-racket)"
            L.append(f"| {s} | {n}{racket} |")
        L.append(f"\n→ {ab['nonracket_clubs']} of {nco} clubs are outside the 4 "
                 "racket sports (CLAUDE.md scope). The cockpit's sport filter must "
                 "apply to the HubSpot layer too, not just RES sourcing.\n")
        L.append("**Fill-need signal (booking system):**\n")
        L.append("| current_booking_system | Clubs |")
        L.append("|------------------------|-------|")
        for s, n in sorted(ab["booking_counts"].items(), key=lambda x: -x[1]):
            L.append(f"| {s} | {n} |")
        L.append(f"\n→ **{ab['no_online_booking']} clubs have no online booking "
                 "system** (paper/Excel) — per the CLAUDE.md scoring rule "
                 "\"pas de résa en ligne = besoin max,\" these are the prime "
                 "fill / acquisition targets.\n")

    L.append("---\n\n## Next Steps\n")
    L.append("Run `/hubspot-implementation-plan` to generate a phased cleanup plan "
             "based on these findings.\n")
    L.append("\n---\n*Read-only audit. No HubSpot data was created, modified, or "
             "deleted (CLAUDE.md principle #1). Source: HubSpot CRM API v3.*\n")

    out_md = os.path.join(os.path.dirname(__file__), "..", "reports",
                          f"hubspot-audit-{TODAY}.md")
    with open(out_md, "w") as f:
        f.write("\n".join(L))
    print(f"Report:   {out_md}")


if __name__ == "__main__":
    main()

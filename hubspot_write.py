"""
hubspot_write.py — UNIQUE frontière d'écriture HubSpot (CLAUDE.md #3).
Aucun autre module n'écrit. Cadre Lusser : appelé seulement depuis le bouton Valider de l'UI,
après aperçu humain. dry_run=True (défaut) ne fait AUCUN appel d'écriture.
Dédup = signaler & ignorer. read-back = relecture de la fiche créée.
"""
import requests

from pipeline import _load_token, fill_score, parse_club_sports

BASE = "https://api.hubapi.com/crm/v3/objects"
BASE_V4 = "https://api.hubapi.com/crm/v4/objects"          # associations « default » (robuste)
DEAL_PIPELINE = "default"
DEAL_STAGE_ENTRY = "appointmentscheduled"          # Qualify Club Fit (phase 1)
PRIORITY = {"Hot": "high", "Warm": "medium", "Cold": "low"}
DEAL_DESC_MAX = 500                                # garde-fou longueur description deal

# Listes déroulantes RÉELLES du portail (enum strict -> HubSpot rejette toute valeur hors liste).
# Miroir des picklists company (rafraîchir via GET /crm/v3/properties/companies/<prop> si le CRM change).
ENUM_VALUES = {
    "sport_category": {"Tennis", "Padel", "Badminton", "Squash", "Multi-raquettes",
                       "Basket", "Beach volley", "Foot 5"},
    "current_booking_system": {"Ten'Up (FFT)", "BalleJaune", "Gestion Sports",
                               "Anybuddy natif", "Aucun (papier/Excel)", "Autre"},
}


def _validate_enums(props):
    """Lusser : écarte toute valeur hors picklist HubSpot AVANT écriture (sinon rejet 400 silencieux).
    Renvoie (props_nettoyés, warnings). Ne réécrit jamais une valeur : une valeur douteuse est IGNORÉE."""
    clean, warnings = {}, []
    for k, v in props.items():
        allowed = ENUM_VALUES.get(k)
        if allowed is not None and str(v).strip() and v not in allowed:
            warnings.append(f"{k}='{v}' hors picklist HubSpot -> ignoré")
            continue
        clean[k] = v
    return clean, warnings


def _headers():
    return {"Authorization": f"Bearer {_load_token()}", "Content-Type": "application/json"}


def build_payloads(rec):
    """PUR : construit les payloads Company / Deal(si Hot) / Contact à partir d'un lead nettoyé+enrichi."""
    sports, _, _ = parse_club_sports(rec.get("sport_category", ""))
    score, tier = fill_score(rec.get("number_of_courts", ""),
                             rec.get("current_booking_system", ""), sports)
    company_props = {k: v for k, v in {
        "name": rec.get("company", ""), "domain": rec.get("domain", ""),
        "website": rec.get("website", ""), "phone": rec.get("phone", ""),
        "sport_category": rec.get("sport_category", ""),
        "number_of_courts": rec.get("number_of_courts", ""),
        "current_booking_system": rec.get("current_booking_system", ""),
        "city": rec.get("city", ""), "address": rec.get("address", ""), "zip": rec.get("zip", ""),
    }.items() if str(v).strip()}
    company_props, enum_warnings = _validate_enums(company_props)   # écarte les valeurs hors picklist

    contact = None
    if str(rec.get("email", "")).strip() or str(rec.get("firstname", "")).strip():
        contact = {"properties": {k: v for k, v in {
            "email": rec.get("email", ""), "firstname": rec.get("firstname", ""),
            "lastname": rec.get("lastname", ""), "phone": rec.get("phone", ""),
        }.items() if str(v).strip()}}

    deal = None
    if tier == "Hot":
        deal_props = {"dealname": rec.get("company", "") or "Nouveau club",
                      "pipeline": DEAL_PIPELINE,
                      "dealstage": rec.get("_deal_stage") or DEAL_STAGE_ENTRY,
                      "hs_priority": PRIORITY["Hot"]}
        rationale = str(rec.get("deal_rationale", "")).strip()
        if rationale:                                  # justif agent IA #3 -> persistée sur le deal
            deal_props["description"] = rationale[:DEAL_DESC_MAX]
        deal = {"properties": deal_props}

    return {"company": {"properties": company_props}, "deal": deal, "contact": contact,
            "tier": tier, "score": score, "warnings": enum_warnings}


def search_existing(domain, name):
    """Dédup (LECTURE) : cherche une company par domaine puis par nom exact. Renvoie {id,...} ou None."""
    payload = {"limit": 1, "properties": ["name", "domain"]}
    if domain:
        payload["filterGroups"] = [{"filters": [{"propertyName": "domain", "operator": "EQ", "value": domain}]}]
    elif name:
        payload["filterGroups"] = [{"filters": [{"propertyName": "name", "operator": "EQ", "value": name}]}]
    else:
        return None
    try:
        r = requests.post(f"{BASE}/companies/search", headers=_headers(), json=payload, timeout=30)
        if r.status_code == 200:
            res = r.json().get("results") or []
            return res[0] if res else None
    except requests.RequestException:
        pass
    return None


def _read_back(object_type, obj_id):
    try:
        r = requests.get(f"{BASE}/{object_type}/{obj_id}", headers=_headers(), timeout=30)
        return r.status_code == 200
    except requests.RequestException:
        return False


def _associate(from_type, from_id, to_type, to_id):
    """Association v4 « default » (label standard du portail). Renvoie True si liée."""
    url = f"{BASE_V4}/{from_type}/{from_id}/associations/default/{to_type}/{to_id}"
    try:
        r = requests.put(url, headers=_headers(), timeout=30)
        return r.status_code in (200, 201)
    except requests.RequestException:
        return False


def create_lead(rec, dry_run=True):
    """Crée Company [+ Deal Hot] [+ Contact] avec dédup et read-back. dry_run=True n'écrit RIEN."""
    p = build_payloads(rec)
    existing = search_existing(rec.get("domain", ""), rec.get("company", ""))
    report = {"company": rec.get("company", ""), "tier": p["tier"], "dry_run": dry_run,
              "duplicate": bool(existing), "created": {}, "errors": [],
              "warnings": list(p.get("warnings", [])),
              "would_create": {"company": not existing,
                               "deal": bool(p["deal"]) and not existing,
                               "contact": bool(p["contact"]) and not existing}}

    if existing:
        report["note"] = "déjà dans HubSpot -> ignoré"
        return report
    if dry_run:
        return report

    # --- écriture réelle ---
    try:
        rc = requests.post(f"{BASE}/companies", headers=_headers(), json=p["company"], timeout=30)
        rc.raise_for_status()
        cid = rc.json()["id"]
        report["created"]["company"] = {"id": cid, "read_back": _read_back("companies", cid)}

        if p["contact"]:
            rk = requests.post(f"{BASE}/contacts", headers=_headers(), json=p["contact"], timeout=30)
            if rk.status_code in (200, 201):
                ctid = rk.json()["id"]
                linked = _associate("companies", cid, "contacts", ctid)
                report["created"]["contact"] = {"id": ctid, "read_back": _read_back("contacts", ctid),
                                                "associated": linked}

        if p["deal"]:
            rd = requests.post(f"{BASE}/deals", headers=_headers(), json=p["deal"], timeout=30)
            if rd.status_code in (200, 201):
                did = rd.json()["id"]
                linked = _associate("companies", cid, "deals", did)
                report["created"]["deal"] = {"id": did, "read_back": _read_back("deals", did),
                                             "associated": linked}
    except requests.RequestException as e:
        report["errors"].append(str(e))
    return report

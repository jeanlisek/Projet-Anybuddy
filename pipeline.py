"""
pipeline.py — Couche « mes clubs » + moteur de réconciliation géo (HubSpot ↔ RES).

LECTURE SEULE sur HubSpot (CLAUDE.md #1 & #3). Aucune écriture, aucune méthode d'écriture ici.
Tout vit EN MÉMOIRE : on ne réécrit rien dans HubSpot et on ne stocke que des CSV de backlog humain.

Waterfall géo pour chaque club (CLAUDE.md #2 : préférer coords natives RES, BAN secours, jamais inventer) :
  1. Match RES exact   : slug(nom)+CP identiques -> hériter coord native RES        -> AUTO
  2. Match RES fuzzy   : token_set_ratio >= 90 + sport OK + corroboration géo positive -> AUTO
  3. RES à confirmer   : candidat plausible non confiant -> file de revue (NON plotté)
  4. BAN secours       : pas de match RES mais adresse/ville réelle -> api-adresse.data.gouv.fr (jamais le nom)
  5. FLAG              : rien -> liste « non géolocalisés », aucune coordonnée inventée

Puis scoring remplissage réel (remplace le hack « GPS présent -> Hot ») : capacité + besoin résa + demande sport.

Source marché : Ministère des Sports — Data ES (RES).
"""
import json
import os
import re
import time

import pandas as pd
import requests
from rapidfuzz import fuzz
from dotenv import load_dotenv

from anybuddy_sourcing import slug, get_market, in_france, SPORT_NAMES, insee_to_dep

# --- HubSpot (lecture seule) ---
HUBSPOT_COMPANIES = "https://api.hubapi.com/crm/v3/objects/companies"
HUBSPOT_PROPS = ["name", "sport_category", "number_of_courts",
                 "current_booking_system", "city", "address", "zip",
                 "anybuddy_latitude", "anybuddy_longitude", "geo_precision",
                 "latitude", "longitude", "lat", "long"]  # coords si déjà présentes (CLAUDE.md #2)
SPORTS = SPORT_NAMES                         # les 7 sports Anybuddy (aucune exclusion)
HIGH_DEMAND = {"Padel", "Foot 5", "Basket"}  # sports forte demande -> +8 (modèle scoring Flow #1)
MULTI = {"Multi-sport", "Multi-raquettes"}   # valeurs sport_category « plusieurs sports »

# --- BAN (géocodeur de secours) ---
BAN_URL = "https://api-adresse.data.gouv.fr/search/"
BAN_BULK_URL = "https://api-adresse.data.gouv.fr/search/csv/"   # #5 géocodage en lot (1 appel)
BAN_MIN_SCORE = 0.6
BAN_OK_TYPES = {"housenumber", "street", "municipality"}
BAN_CACHE_PATH = os.path.join(os.path.dirname(__file__), ".cache", "ban_geocode.json")
_ban_cache = None

# --- Seuils de matching (version STRICTE : corroboration géo obligatoire pour AUTO) ---
RATIO_AUTO = 90          # token_set_ratio minimum pour un AUTO
RATIO_REVIEW_MIN = 75    # en dessous -> reject
CITY_MATCH = 85          # fuzzy match ville HubSpot <-> commune RES
TOP2_MARGIN = 5          # 2 candidats à moins de 5 pts -> ambigu -> revue

STOPWORDS = {
    # descripteurs génériques de sport / lieu (non discriminants pour le matching)
    "club", "tennis", "padel", "squash", "badminton", "basket", "foot", "football",
    "futsal", "volley", "volleyball", "beach", "complexe", "centre", "sportif",
    "sportive", "municipal", "municipale", "stade", "city", "sport", "sports",
    "le", "la", "les", "de", "du", "des", "d", "l", "et", "the",
}
REPORTS = os.path.join(os.path.dirname(__file__), "reports")


# --------------------------------------------------------------------------
# 1. Lecture HubSpot (déterministe, read-only)
# --------------------------------------------------------------------------
def _load_token():
    load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
    token = os.getenv("HUBSPOT_TOKEN") or os.getenv("HUBSPOT_API_TOKEN")
    if not token:
        raise RuntimeError("HUBSPOT_TOKEN absent du .env")
    return token


_COMPANY_COLS = ["company_id", "name", "sport_category", "number_of_courts",
                 "current_booking_system", "city", "zip", "address",
                 "hs_lat", "hs_long", "hs_geo_precision"]


def _company_record(cid, p):
    """Mappe les propriétés HubSpot -> schéma cockpit (partagé SDK + REST)."""
    return {
        "company_id": cid,
        "name": p.get("name") or "",
        "sport_category": p.get("sport_category") or "",
        "number_of_courts": p.get("number_of_courts") or "",
        "current_booking_system": p.get("current_booking_system") or "",
        "city": p.get("city") or "",
        "zip": p.get("zip") or "",
        "address": p.get("address") or "",
        "hs_lat": p.get("anybuddy_latitude") or p.get("latitude") or p.get("lat") or "",
        "hs_long": p.get("anybuddy_longitude") or p.get("longitude") or p.get("long") or "",
        "hs_geo_precision": p.get("geo_precision") or "",
    }


def _companies_via_sdk(token):
    """#7 : lecture via le SDK officiel HubSpot (pagination/retry gérés en interne). READ-ONLY."""
    from hubspot import HubSpot
    client = HubSpot(access_token=token)
    objs = client.crm.companies.get_all(properties=HUBSPOT_PROPS)   # itère toutes les pages
    return [_company_record(o.id, o.properties or {}) for o in objs]


def _companies_via_rest(token):
    """Repli REST manuel si le SDK est indisponible/échoue. READ-ONLY."""
    headers = {"Authorization": f"Bearer {token}"}
    out, after = [], None
    while True:
        params = {"limit": 100, "properties": ",".join(HUBSPOT_PROPS)}
        if after:
            params["after"] = after
        r = requests.get(HUBSPOT_COMPANIES, headers=headers, params=params, timeout=60)
        r.raise_for_status()
        data = r.json()
        for c in data.get("results", []):
            out.append(_company_record(c.get("id"), c.get("properties", {})))
        after = data.get("paging", {}).get("next", {}).get("after")
        if not after:
            break
    return out


def read_hubspot_companies():
    """Lit toutes les companies HubSpot (les clubs). SDK officiel d'abord, repli REST. AUCUNE écriture.
    `columns=` garantit un DataFrame typé même si HubSpot renvoie 0 company (portail vide / scope manquant)."""
    token = _load_token()
    try:
        rows = _companies_via_sdk(token)
    except Exception:
        rows = _companies_via_rest(token)            # le SDK n'est pas là / a échoué -> REST
    return pd.DataFrame(rows, columns=_COMPANY_COLS)


# --------------------------------------------------------------------------
# 2. Filtre raquette (CLAUDE.md #5)
# --------------------------------------------------------------------------
def parse_club_sports(sport_category):
    """sport_category HubSpot (1..n) -> set des sports Anybuddy présents (+ marqueur Multi)."""
    raw = str(sport_category or "").replace(";", ",")
    vals = {v.strip() for v in raw.split(",") if v.strip()}
    sports = {v for v in vals if v in SPORTS}
    is_multi = bool(MULTI & vals) or len(sports) > 1
    return sports, is_multi, vals


def filter_in_scope(df):
    """Ajoute la colonne `scope` : 'anybuddy' (au moins 1 des 7 sports) ou 'autre'.
    Aucune exclusion des sports Anybuddy — tous les clubs raquette ET non-raquette sont gardés."""
    def scope(sc):
        sports, _, vals = parse_club_sports(sc)
        return "anybuddy" if (sports or (MULTI & vals)) else "autre"
    df = df.copy()
    df["scope"] = df["sport_category"].map(scope)
    return df


# --------------------------------------------------------------------------
# 3. Matching RES <-> HubSpot
# --------------------------------------------------------------------------
def _tokens(s):
    return {t for t in slug(s).split("-") if len(t) >= 2 and t not in STOPWORDS}


def build_inverted_index(res_df):
    """token -> liste d'index de lignes RES, pour le blocking (pas de scan O(n) flou)."""
    inv = {}
    toks_by_row = []
    for i, row in enumerate(res_df.itertuples(index=False)):
        toks = _tokens(row.inst_nom)
        toks_by_row.append(toks)
        for t in toks:
            inv.setdefault(t, []).append(i)
    return inv, toks_by_row


def _geo_corroborates(club, res_row):
    """Corroboration géo POSITIVE (l'absence ne vaut JAMAIS accord). dep seul ne suffit pas."""
    czip, ccity = str(club["zip"])[:5], club["city"]
    if czip and str(res_row["inst_cp"])[:5] == czip:
        return True
    if ccity and res_row["commune"] and fuzz.token_set_ratio(slug(ccity), slug(res_row["commune"])) >= CITY_MATCH:
        return True
    return False


def match_club(club, res_df, inv):
    """Renvoie la décision de match : {decision, best, candidates(top3), reason}."""
    club_tokens = _tokens(club["name"])
    if not club_tokens:
        return {"decision": "reject", "best": None, "candidates": [], "reason": "nom non discriminant"}

    # candidats = lignes RES partageant >=1 token
    cand_idx = set()
    for t in club_tokens:
        cand_idx.update(inv.get(t, []))
    if not cand_idx:
        return {"decision": "reject", "best": None, "candidates": [], "reason": "aucun candidat RES"}

    club_slug = slug(club["name"])
    club_sports, is_multi, _ = parse_club_sports(club["sport_category"])
    scored = []
    for i in cand_idx:
        rr = res_df.iloc[i]
        ratio = fuzz.token_set_ratio(club_slug, rr["slug"])
        sport_ok = bool(club_sports & set(rr["sports"])) or is_multi
        scored.append((ratio, sport_ok, i))
    scored.sort(key=lambda x: -x[0])
    top = scored[:3]
    candidates = [{"res_row": res_df.iloc[i], "ratio": ratio, "sport_ok": sport_ok}
                  for ratio, sport_ok, i in top]

    best_ratio, best_sport_ok, best_i = top[0]
    best = res_df.iloc[best_i]

    # conflit de sport franc -> reject
    if not best_sport_ok:
        return {"decision": "reject", "best": best, "candidates": candidates, "reason": "conflit de sport"}
    # nom trop faible -> reject
    if best_ratio < RATIO_REVIEW_MIN:
        return {"decision": "reject", "best": best, "candidates": candidates, "reason": f"ratio {best_ratio} < {RATIO_REVIEW_MIN}"}

    geo_ok = _geo_corroborates(club, best)
    # garde unicité : >=2 candidats forts dans des départements différents -> ambigu
    strong = [res_df.iloc[i] for ratio, ok, i in scored if ratio >= RATIO_AUTO and ok]
    multi_dep = len({r["dep_code"] for r in strong}) > 1
    # 2 meilleurs candidats trop proches -> ambigu
    too_close = len(top) > 1 and (top[0][0] - top[1][0]) < TOP2_MARGIN and top[1][0] >= RATIO_REVIEW_MIN

    # AUTO : ratio fort + corroboration géo positive + pas d'ambiguïté + sport réellement spécifique
    if (best_ratio >= RATIO_AUTO and geo_ok and not multi_dep and not too_close
            and not is_multi and best["sport_category"] != "Multi-sport"
            and best["has_coord"]):
        return {"decision": "auto", "best": best, "candidates": candidates, "reason": "nom+géo concordants"}

    # tout le reste de plausible -> revue humaine (jamais plotté tant que non confirmé)
    if best_ratio >= RATIO_REVIEW_MIN:
        why = []
        if not geo_ok:
            why.append("pas de corroboration géo (ville/CP manquants côté HubSpot)")
        if is_multi or best["sport_category"] == "Multi-sport":
            why.append("sport multi (gate faible)")
        if multi_dep:
            why.append("homonymes dans plusieurs départements")
        if too_close:
            why.append("2 candidats trop proches")
        return {"decision": "review", "best": best, "candidates": candidates,
                "reason": "; ".join(why) or "à confirmer"}

    return {"decision": "reject", "best": best, "candidates": candidates, "reason": "non concluant"}


# --------------------------------------------------------------------------
# 4. BAN (secours, sur ADRESSE uniquement — jamais le nom du club)
# --------------------------------------------------------------------------
def _load_ban_cache():
    global _ban_cache
    if _ban_cache is None:
        try:
            with open(BAN_CACHE_PATH, encoding="utf-8") as f:
                _ban_cache = json.load(f)
        except (OSError, ValueError):
            _ban_cache = {}
    return _ban_cache


def _save_ban_cache():
    if _ban_cache is None:
        return
    os.makedirs(os.path.dirname(BAN_CACHE_PATH), exist_ok=True)
    try:
        tmp = BAN_CACHE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_ban_cache, f)
        os.replace(tmp, BAN_CACHE_PATH)               # écriture atomique (pas de cache tronqué)
    except OSError:
        pass


def _city_from_name(name):
    """Beaucoup de clubs portent leur ville en dernier mot du nom (« Smash Tennis Marseille »).
    On en extrait un candidat ville ; BAN validera. On écarte d'abord les mots non-discriminants
    (numérique, trop court, stopword) pour éviter d'interroger BAN avec du bruit."""
    toks = str(name or "").strip().split()
    if not toks:
        return ""
    last = toks[-1]
    if len(last) < 3 or last.isdigit() or last.lower() in STOPWORDS:
        return ""
    return last


def geocode_ban(query):
    """Géocode une ADRESSE/VILLE via BAN (cache disque). Retourne (lat, lon, precision, commune, dep).
    Self-validant : on n'accepte qu'un résultat housenumber/street/municipality au score >= 0.6, en France."""
    empty = (None, None, None, None, None)
    if not query or not str(query).strip():
        return empty
    q = str(query).strip()
    cache = _load_ban_cache()
    if q in cache:
        return tuple(cache[q]) if cache[q] else empty
    result = empty
    try:
        r = requests.get(BAN_URL, params={"q": q, "limit": 1}, timeout=30)
        time.sleep(0.15)                                   # BAN tolère ~50 req/s ; on reste poli
        if r.status_code == 200:
            feats = r.json().get("features", [])
            if feats:
                f = feats[0]
                props = f.get("properties", {})
                if props.get("score", 0) >= BAN_MIN_SCORE and props.get("type") in BAN_OK_TYPES:
                    lon, lat = f["geometry"]["coordinates"]
                    if in_france(lat, lon):
                        precision = "commune" if props.get("type") == "municipality" else "exact"
                        result = (lat, lon, precision, props.get("city") or "",
                                  insee_to_dep(props.get("citycode"), props.get("postcode")))
    except (requests.RequestException, KeyError, ValueError):
        result = empty
    cache[q] = list(result) if result[0] is not None else None
    return result


def geocode_ban_bulk(queries):
    """#5 : géocode une LISTE d'adresses/villes en UN appel (endpoint CSV BAN) au lieu de ~1,1 s/club.
    Reste BAN-only sur l'ADRESSE (jamais le nom du club) ; met à jour le cache disque.
    Retourne {query: (lat, lon, precision, commune, dep) | (None,)*5}. Échec réseau -> silencieux."""
    import csv as _csv
    import io
    empty = (None, None, None, None, None)
    cache = _load_ban_cache()
    uniq = list(dict.fromkeys(str(q).strip() for q in queries if q and str(q).strip()))
    todo = [q for q in uniq if q not in cache]
    if todo:
        buf = io.StringIO()
        w = _csv.writer(buf)
        w.writerow(["adresse"])
        for q in todo:
            w.writerow([q])
        try:
            r = requests.post(BAN_BULK_URL,
                              files={"data": ("in.csv", buf.getvalue(), "text/csv")},
                              data={"columns": "adresse"}, timeout=180)
            if r.status_code == 200:
                for row in _csv.DictReader(io.StringIO(r.text)):
                    q = (row.get("adresse") or "").strip()
                    try:                                   # BAN renvoie latitude/longitude + result_*
                        score = float(row.get("result_score") or 0)
                        lat, lon = float(row["latitude"]), float(row["longitude"])
                    except (ValueError, KeyError, TypeError):
                        cache[q] = None
                        continue
                    typ = row.get("result_type") or ""
                    if score >= BAN_MIN_SCORE and typ in BAN_OK_TYPES and in_france(lat, lon):
                        precision = "commune" if typ == "municipality" else "exact"
                        cache[q] = [lat, lon, precision, row.get("result_city") or "",
                                    insee_to_dep(row.get("result_citycode"), row.get("result_postcode"))]
                    else:
                        cache[q] = None
        except (requests.RequestException, ValueError):
            pass
    return {q: (tuple(cache[q]) if cache.get(q) else empty) for q in uniq}


# --------------------------------------------------------------------------
# 5. Scoring remplissage réel (remplace le hack GPS->Hot)
# --------------------------------------------------------------------------
def fill_score(number_of_courts, booking_system, club_sports):
    """Capacité + besoin résa + demande sport -> (score, tier Hot/Warm/Cold). Déterministe."""
    try:
        courts = int(float(number_of_courts))
    except (TypeError, ValueError):
        courts = 0
    score = min(courts, 12) * 4                       # capacité, plafonnée à 12 terrains -> 0..48
    b = (booking_system or "").strip().lower()
    if b in ("", "aucun (papier/excel)", "aucun"):    # pas de résa en ligne = besoin max
        score += 30
    elif b in ("ten'up (fft)", "ten’up (fft)", "ballejaune",
               "gestion sports", "anybuddy natif"):    # système de résa connu = besoin faible
        score += 4
    else:                                             # "Autre" / concurrent inconnu
        score += 12
    if club_sports & HIGH_DEMAND:                     # padel / foot 5 / basket = forte demande
        score += 8
    tier = "Hot" if score >= 50 else ("Warm" if score >= 28 else "Cold")
    return score, tier


# --------------------------------------------------------------------------
# 6. Orchestration : couche « mes clubs » géolocalisée + scorée
# --------------------------------------------------------------------------
def _parse_hubspot_coord(lat, lon):
    """Coords déjà présentes côté HubSpot -> (lat, lon) validées, sinon (None, None)."""
    try:
        la, lo = float(lat), float(lon)
    except (TypeError, ValueError):
        return None, None
    return (la, lo) if in_france(la, lo) else (None, None)


def resolve_geo(clubs_df, res_df):
    """Applique le waterfall à chaque club. Retourne (mes_clubs_df, review_rows, unlocated_rows)."""
    inv, _ = build_inverted_index(res_df)
    rows, review, unlocated = [], [], []

    for _, club in clubs_df.iterrows():
        club_sports, _, _ = parse_club_sports(club["sport_category"])
        score, tier = fill_score(club["number_of_courts"], club["current_booking_system"], club_sports)
        base = {
            "company_id": club["company_id"], "name": club["name"],
            "sport_category": club["sport_category"], "scope": club["scope"],
            "number_of_courts": club["number_of_courts"],
            "current_booking_system": club["current_booking_system"],
            "fill_score": score, "tier": tier,
            "lat": None, "lon": None, "geo_source": "none",
            "geo_precision": "none", "matched_res_key": "", "match_score": "",
            "commune": "", "dep": "", "geo_status": "unlocated",
        }

        # sport hors catalogue Anybuddy (cas rare) -> non matché
        if club["scope"] != "anybuddy":
            base["geo_status"] = "out_of_scope"
            rows.append(base)
            continue

        # Étape 0 : coords HubSpot DÉJÀ présentes -> on les garde, on ne re-géocode pas (CLAUDE.md #2)
        hlat, hlon = _parse_hubspot_coord(club.get("hs_lat"), club.get("hs_long"))
        if hlat is not None:
            prec = club.get("hs_geo_precision") or "exact"
            commune = club.get("city") or ""
            cdep = insee_to_dep("", club.get("zip")) or ""
            if not cdep and commune:                  # pas de CP -> dép via BAN sur la commune (mis en cache)
                cdep = geocode_ban(commune)[4] or ""
            base.update(lat=hlat, lon=hlon, geo_source="hubspot", geo_precision=prec,
                        commune=commune, dep=cdep,
                        geo_status="approx_commune" if prec == "commune" else "plotted")
            rows.append(base)
            continue

        m = match_club(club, res_df, inv)
        if m["decision"] == "auto":
            best = m["best"]
            base.update(lat=best["lat"], lon=best["lon"], geo_source="res_match",
                        geo_precision="exact", matched_res_key=best["res_key"],
                        match_score=m["candidates"][0]["ratio"],
                        commune=best["commune"], dep=best["dep_code"], geo_status="plotted")
        elif m["decision"] == "review":
            base.update(geo_status="review", match_score=m["candidates"][0]["ratio"])
            review.append(_review_row(club, m))
            rows.append(base)
            continue
        else:  # reject -> BAN sur adresse/ville réelle, sinon la ville devinée du nom, sinon flag
            query = (club["address"].strip() or club["city"].strip()
                     or _city_from_name(club["name"]))
            lat, lon, precision, bcommune, bdep = (geocode_ban(query) if query
                                                   else (None, None, None, None, None))
            if lat is not None:
                base.update(lat=lat, lon=lon, geo_source="ban", geo_precision=precision,
                            commune=bcommune or "", dep=bdep or "",
                            geo_status="plotted" if precision == "exact" else "approx_commune")
            else:
                unlocated.append({"company_id": club["company_id"], "name": club["name"],
                                  "sport_category": club["sport_category"],
                                  "reason": m["reason"]})
        rows.append(base)

    return pd.DataFrame(rows), review, unlocated


def _review_row(club, m):
    row = {"company_id": club["company_id"], "name_hubspot": club["name"],
           "sport_category": club["sport_category"], "chosen_res_key": ""}
    for n, cand in enumerate(m["candidates"], 1):
        rr = cand["res_row"]
        row[f"top{n}_res_key"] = rr["res_key"]
        row[f"top{n}_nom"] = rr["inst_nom"]
        row[f"top{n}_commune"] = f'{rr["inst_cp"]} {rr["commune"]} ({rr["dep_code"]})'
        row[f"top{n}_score"] = cand["ratio"]
    return row


def _prewarm_ban(clubs):
    """#5 : pré-géocode en UN appel BAN bulk toutes les adresses des clubs in-scope sans coord HubSpot.
    resolve_geo lira ensuite le cache (au lieu de ~1,1 s/club). Best-effort, jamais bloquant."""
    queries = []
    for _, club in clubs.iterrows():
        if club["scope"] != "anybuddy":
            continue
        if _parse_hubspot_coord(club.get("hs_lat"), club.get("hs_long"))[0] is not None:
            continue
        q = (str(club.get("address") or "").strip() or str(club.get("city") or "").strip()
             or _city_from_name(club.get("name")))
        if q:
            queries.append(q)
    if queries:
        try:
            geocode_ban_bulk(queries)
        except Exception:
            pass                                         # outage BAN -> resolve_geo retombe sur le 1-à-1


def build_clubs_layer(territory=None, use_cache=True):
    """Pipeline complet -> DataFrame « mes clubs » (en mémoire) + écrit les CSV de backlog."""
    clubs = filter_in_scope(read_hubspot_companies())
    res_df = get_market(territory=territory, use_cache=use_cache)
    _prewarm_ban(clubs)                                  # #5 géocodage en lot (1 appel) avant le waterfall
    mes_clubs, review, unlocated = resolve_geo(clubs, res_df)
    try:                                                 # #3/#6 enrichissement géo réel (dép sjoin, commune reverse)
        import geo
        mes_clubs = geo.enrich_geo(mes_clubs)
    except Exception:
        pass                                             # lib géo absente / offline -> couche inchangée
    _save_ban_cache()                                    # persiste les géocodages (perf au reload)

    os.makedirs(REPORTS, exist_ok=True)
    if review:
        pd.DataFrame(review).to_csv(os.path.join(REPORTS, "clubs_to_review.csv"), index=False)
    if unlocated:
        pd.DataFrame(unlocated).to_csv(os.path.join(REPORTS, "clubs_unlocated.csv"), index=False)
    return mes_clubs, res_df


# --------------------------------------------------------------------------
# 7. Zones blanches : densité RES élevée ET présence Anybuddy faible/nulle
# --------------------------------------------------------------------------
WZ_MIN_COURTS = 8        # une commune « dense » au sens marché (seuil ajustable)


def _base_commune(c):
    """Normalise les arrondissements vers la commune-mère : « Paris 13e Arrondissement » -> « paris »."""
    return re.sub(r"\s+\d+\s*e?\s*arrondissement$", "", str(c or "").strip(), flags=re.I).lower()


def compute_white_zones(res_df, mes_clubs, min_courts=WZ_MIN_COURTS):
    """Maille (dép, commune) : marché RES vs présence Anybuddy. La présence est créditée sur la clé
    (dép, commune-MÈRE) -> robuste aux homonymes inter-départements (B1) ET aux arrondissements (B2).
    `anybuddy` = 1 si la commune a au moins un club Anybuddy, sinon 0."""
    located = mes_clubs[mes_clubs["geo_status"].isin(["plotted", "approx_commune"])]
    present = set()
    if len(located):
        for d, c in zip(located["dep"], located["commune"]):
            if str(c).strip():
                present.add((str(d), _base_commune(c)))
    res = res_df.copy()
    res["_anybuddy"] = [(str(d), _base_commune(c)) in present
                        for d, c in zip(res["dep_code"], res["commune"])]
    g = res.groupby(["dep_code", "commune"], as_index=False).agg(
        res_installations=("res_key", "nunique"),
        res_courts=("courts", "sum"),
        anybuddy=("_anybuddy", "max"),
    )
    g["anybuddy"] = g["anybuddy"].astype(int)
    g["coverage_pct"] = (g["anybuddy"] / g["res_installations"] * 100).round(1).clip(upper=100)
    g["white_zone"] = (g["anybuddy"] == 0) & (g["res_courts"] >= min_courts)
    return g.sort_values(["white_zone", "res_courts"], ascending=[False, False])


def commune_market_context(dep, commune, res_df, mes_clubs, min_courts=WZ_MIN_COURTS):
    """Contexte marché/couverture de la commune d'un lead : terrains RES, présence Anybuddy, zone blanche.
    Sert à rendre la justification de deal STRATÉGIQUE (North Star = remplissage/couverture)."""
    base = _base_commune(commune)
    deps = str(dep or "")
    empty = {"res_courts": 0, "res_installations": 0, "anybuddy": 0, "white_zone": False}
    if not base or not deps:
        return empty
    res_c = res_df[(res_df["dep_code"].astype(str) == deps)
                   & (res_df["commune"].map(_base_commune) == base)]
    res_courts = int(res_c["courts"].sum()) if len(res_c) else 0
    res_inst = int(res_c["res_key"].nunique()) if len(res_c) else 0
    located = mes_clubs
    if "geo_status" in mes_clubs:
        located = mes_clubs[mes_clubs["geo_status"].isin(["plotted", "approx_commune"])]
    ab = located[(located["dep"].astype(str) == deps)
                 & (located["commune"].map(_base_commune) == base)] if len(located) else located
    anybuddy = int(len(ab))
    return {"res_courts": res_courts, "res_installations": res_inst, "anybuddy": anybuddy,
            "white_zone": bool(anybuddy == 0 and res_courts >= min_courts)}


def top_targets(res_df, mes_clubs, white_zones, n=20):
    """Top installations RES en zone blanche, triées par potentiel de remplissage.
    Score marché = capacité (terrains) + bonus sport forte demande. Booking inconnu (RES)."""
    matched_keys = set(
        mes_clubs.loc[mes_clubs["geo_source"] == "res_match", "matched_res_key"].dropna()
    )
    wz = set(zip(white_zones.loc[white_zones["white_zone"], "dep_code"],
                 white_zones.loc[white_zones["white_zone"], "commune"]))
    cand = res_df[~res_df["res_key"].isin(matched_keys)].copy()
    cand = cand[[(d, c) in wz for d, c in zip(cand["dep_code"], cand["commune"])]]
    if cand.empty:
        return cand
    cand["market_score"] = [
        min(int(ct), 12) * 4 + (8 if set(sp) & HIGH_DEMAND else 0)
        for ct, sp in zip(cand["courts"], cand["sports"])
    ]
    cand["maps"] = ("https://www.google.com/maps/search/?api=1&query="
                    + (cand["inst_nom"].fillna("") + " " + cand["commune"].fillna(""))
                    .str.replace(" ", "+", regex=False))
    return cand.sort_values("market_score", ascending=False).head(n)


if __name__ == "__main__":
    mes_clubs, res_df = build_clubs_layer(territory=None, use_cache=True)
    n = len(mes_clubs)
    inscope = mes_clubs[mes_clubs["scope"] == "anybuddy"]
    print(f"Clubs HubSpot : {n}  ({len(inscope)} dans le catalogue Anybuddy / {n - len(inscope)} autres)")
    print("Statut géo :")
    print(inscope["geo_status"].value_counts().to_string())
    print("\nPaliers (scoring remplissage) :")
    print(inscope["tier"].value_counts().to_string())
    plotted = inscope[inscope["geo_status"] == "plotted"]
    if len(plotted):
        print("\nClubs localisés (extrait) :")
        print(plotted[["name", "sport_category", "tier", "geo_source", "lat", "lon"]].head(10).to_string(index=False))
    print(f"\nMarché total RES : {len(res_df)} installations.")
    wz = compute_white_zones(res_df, mes_clubs)
    print(f"Communes : {len(wz)} | zones blanches : {int(wz['white_zone'].sum())} "
          f"| couverture nationale : {inscope[inscope['geo_status']=='plotted'].shape[0]}/{len(res_df)} installations")
    print("Backlog -> reports/clubs_to_review.csv & clubs_unlocated.csv")

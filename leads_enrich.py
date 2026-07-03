"""
leads_enrich.py — Enrichissement par de VRAIES sources (LECTURE SEULE), avec provenance.
Sources : BAN (adresse/GPS), API Recherche-entreprises (SIRENE), Google Places (clé optionnelle),
texte du site (pour l'agent contact). Jamais d'invention : un champ sans source reste vide.
"""
import re

import requests
from rapidfuzz import fuzz

from anybuddy_sourcing import slug
from pipeline import (geocode_ban, build_inverted_index, _tokens,
                      _geo_corroborates, RATIO_AUTO)
from leads_agents import agent_extract_contact

RECHERCHE_ENTREPRISES = "https://recherche-entreprises.api.gouv.fr/search"
PLACES_SEARCH = "https://places.googleapis.com/v1/places:searchText"   # Places API (New)


def _phone_plus33(raw):
    d = re.sub(r"\D", "", str(raw or ""))
    if not d:
        return ""
    if d.startswith("33"):
        return "+" + d
    if d.startswith("0"):
        return "+33" + d[1:]
    return "+33" + d if len(d) == 9 else ""


def _parse_sirene(payload):
    res = (payload or {}).get("results") or []
    if not res:
        return {}
    r0 = res[0]
    siege = r0.get("siege") or {}
    return {"company_legal": r0.get("nom_complet") or "", "siren": r0.get("siren") or "",
            "address": siege.get("adresse") or "", "zip": siege.get("code_postal") or "",
            "city": (siege.get("libelle_commune") or "").title()}


def fetch_recherche_entreprises(name, city):
    """API Recherche-entreprises (SIRENE, gratuit). Renvoie {company_legal,siren,address,zip,city} ou {}."""
    try:
        q = " ".join(x for x in [name, city] if x)
        r = requests.get(RECHERCHE_ENTREPRISES, params={"q": q, "page": 1, "per_page": 1}, timeout=20)
        if r.status_code == 200:
            return _parse_sirene(r.json())
    except (requests.RequestException, ValueError):
        pass
    return {}


def _parse_places(place):
    """Extrait tél/site d'un objet 'place' de la Places API (New)."""
    p = place or {}
    phone = p.get("nationalPhoneNumber") or p.get("internationalPhoneNumber") or ""
    return {"phone": _phone_plus33(phone), "website": p.get("websiteUri") or ""}


def fetch_google_places(name, city, key):
    """Places API (New) — Text Search. Renvoie {phone,website} ou {}. Sans clé -> {} (dégradé propre)."""
    if not key:
        return {}
    try:
        q = " ".join(x for x in [name, city] if x)
        headers = {"Content-Type": "application/json", "X-Goog-Api-Key": key,
                   "X-Goog-FieldMask": ("places.nationalPhoneNumber,places.internationalPhoneNumber,"
                                        "places.websiteUri,places.displayName")}
        body = {"textQuery": q, "languageCode": "fr", "regionCode": "FR", "maxResultCount": 1}
        r = requests.post(PLACES_SEARCH, headers=headers, json=body, timeout=20)
        if r.status_code == 200:
            places = r.json().get("places") or []
            if places:
                return _parse_places(places[0])
    except (requests.RequestException, ValueError, KeyError):
        pass
    return {}


CONTACT_PATHS = ["contact", "nous-contacter", "contactez-nous", "mentions-legales"]
_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
_MAILTO_RE = re.compile(r"mailto:([a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})")
# domaines/local-parts d'emails « bidons » présents dans le code des sites (à ignorer)
_JUNK_DOMAINS = ("example.com", "domain.com", "yourdomain.com", "somemail.com", "email.com",
                 "sentry.io", "wixpress.com", "w3.org", "schema.org", "googleapis.com",
                 "gstatic.com", "cloudflare.com", "jquery.com")
_JUNK_LOCAL = ("yourname", "somename", "exemple", "example", "votre", "your")


def _fetch_one(url):
    """Télécharge UNE page et renvoie son HTML BRUT (pas strippé). '' si indisponible. Déterministe."""
    try:
        r = requests.get(url, timeout=15, headers={"User-Agent": "AnybuddyCockpit/1.0"})
        if r.status_code == 200:
            return r.text
    except requests.RequestException:
        pass
    return ""


def _site_domain(url):
    v = re.sub(r"^https?://", "", str(url or "").strip().lower()).split("/")[0]
    return re.sub(r"^www\.", "", v)


def _email_ok(e):
    loc, _, dom = e.partition("@")
    if any(dom.endswith(j) for j in _JUNK_DOMAINS):
        return False
    if dom.endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")):
        return False
    return not any(k in loc for k in _JUNK_LOCAL)


def _harvest_email(raw_pages, site_domain, club_slug):
    """Meilleur email depuis le HTML brut : mailto d'abord, puis domaine du site, puis nom du club.
    Jamais inventé : uniquement des emails réellement présents dans le HTML, hors placeholders."""
    mail, inline = [], []
    for h in raw_pages:
        mail += [m.lower() for m in _MAILTO_RE.findall(h)]
        inline += [e.lower() for e in _EMAIL_RE.findall(h)]
    mail = [e for e in dict.fromkeys(mail) if _email_ok(e)]
    inline = [e for e in dict.fromkeys(inline) if _email_ok(e)]
    if mail:
        return mail[0]                                    # lien mailto = le plus fiable
    for e in inline:                                      # email au domaine du site
        if site_domain and e.endswith("@" + site_domain):
            return e
    toks = [t for t in (club_slug or "").split("-") if len(t) >= 4]
    for e in inline:                                      # local-part qui reprend le nom du club
        if any(t in e.split("@")[0] for t in toks):
            return e
    return ""


def fetch_site(url, site_domain="", club_slug=""):
    """Télécharge accueil + pages contact/mentions légales. Renvoie (texte_visible, meilleur_email).
    Python télécharge les pages (l'IA ne browse JAMAIS) ; l'email est extrait du HTML réel."""
    if not url:
        return "", ""
    base = (url if url.startswith("http") else "https://" + url).rstrip("/")
    m = re.match(r"(https?://[^/]+)", base)
    root = m.group(1) if m else base                      # domaine racine (l'URL peut viser une sous-page)
    urls, seen = [], set()
    for u in [base] + [f"{root}/{p}" for p in CONTACT_PATHS]:
        if u not in seen:
            seen.add(u); urls.append(u)
    raw_pages, texts, tlen = [], [], 0
    for u in urls:
        h = _fetch_one(u)
        if not h:
            continue
        raw_pages.append(h)
        texts.append(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h)))
        tlen += len(texts[-1])
        if tlen > 12000:
            break
    return " ".join(texts)[:12000], _harvest_email(raw_pages, site_domain, club_slug)


def _set(rec, field, value, source):
    """Ne remplit que si le champ est vide et la valeur non vide ; trace la source."""
    if value and not str(rec.get(field, "")).strip():
        rec[field] = value
        rec.setdefault("_sources", {})[field] = source


# --- Nombre de terrains depuis le RES (source officielle, jamais inventé) -----
def build_market_index(market_df):
    """Index inversé token->lignes du marché RES, à construire UNE fois avant une série d'enrichissements."""
    inv, _ = build_inverted_index(market_df)
    return inv


RACKET_SPORTS = {"Tennis", "Padel", "Badminton", "Squash"}   # HubSpot n'a que "Multi-raquettes"


def _res_sport_to_hubspot(res_row):
    """Traduit le sport RES en valeur ACCEPTÉE par l'enum HubSpot `sport_category`.
    Sport unique -> tel quel (Tennis/Padel/…). RES "Multi-sport" -> "Multi-raquettes" SI et seulement si
    tous les sports du complexe sont des sports de raquette ; sinon "" (un stade foot+athlé n'a pas
    d'enum valide -> on laisse vide plutôt que d'écrire une valeur rejetée/trompeuse). Jamais inventé."""
    sport = str(res_row.get("sport_category") or "").strip()
    if sport and sport != "Multi-sport":
        return sport
    if sport == "Multi-sport":
        sports_list = list(res_row.get("sports") or [])
        if sports_list and all(s in RACKET_SPORTS for s in sports_list):
            return "Multi-raquettes"
        return ""
    return ""


def enrich_from_res(rec, market_df, index):
    """Remplit number_of_courts ET sport_category depuis le RES si match FIABLE
    (nom fort >= RATIO_AUTO + géo corroborée par CP/ville). Ne touche pas ce qui est déjà renseigné ;
    laisse vide si pas de match sûr (homonyme d'une autre ville rejeté) -> jamais inventé. Source = RES."""
    need_courts = not str(rec.get("number_of_courts", "")).strip()
    need_sport = not str(rec.get("sport_category", "")).strip()
    if not (need_courts or need_sport):        # rien à récupérer -> on n'appelle pas le RES
        return rec
    toks = _tokens(rec.get("company", ""))
    if not toks:
        return rec
    cand = set()
    for t in toks:
        cand.update(index.get(t, []))
    if not cand:
        return rec
    club_slug = slug(rec.get("company", ""))
    best_ratio, best_i = -1, None
    for i in cand:
        ratio = fuzz.token_set_ratio(club_slug, market_df.iloc[i]["slug"])
        if ratio > best_ratio:
            best_ratio, best_i = ratio, i
    if best_i is None or best_ratio < RATIO_AUTO:
        return rec
    best = market_df.iloc[best_i]
    club = {"zip": rec.get("zip", ""), "city": rec.get("city", "")}
    if not _geo_corroborates(club, best):      # bonne commune obligatoire (évite les homonymes)
        return rec
    if best.get("courts"):
        _set(rec, "number_of_courts", str(int(best["courts"])), "RES")
    sport = _res_sport_to_hubspot(best)        # mappe vers un enum HubSpot valide (jamais "Multi-sport")
    if sport:
        _set(rec, "sport_category", sport, "RES")
    return rec


# Rétro-compatibilité (l'ancienne API ne remplissait que les terrains).
enrich_courts_from_res = enrich_from_res


def enrich_lead(rec, places_key=None, market=None, market_index=None):
    """Complète les champs vides depuis les vraies sources, avec provenance. Best-effort, non bloquant.
    Si `market` (DataFrame RES) + `market_index` fournis -> tente aussi le nombre de terrains via le RES."""
    rec = dict(rec)
    rec.setdefault("_sources", {})

    # BAN : ville/commune depuis l'adresse ou la ville
    query = (rec.get("address") or "").strip() or (rec.get("city") or "").strip()
    if query:
        _lat, _lon, _prec, commune, _dep = geocode_ban(query)
        if commune:
            _set(rec, "city", commune, "BAN")

    # SIRENE : raison sociale / adresse / CP / ville
    sir = fetch_recherche_entreprises(rec.get("company", ""), rec.get("city", ""))
    _set(rec, "address", sir.get("address", ""), "SIRENE")
    _set(rec, "zip", sir.get("zip", ""), "SIRENE")
    _set(rec, "city", sir.get("city", ""), "SIRENE")

    # Google Places : téléphone / site web
    pl = fetch_google_places(rec.get("company", ""), rec.get("city", ""), places_key)
    _set(rec, "phone", pl.get("phone", ""), "Places")
    _set(rec, "website", pl.get("website", ""), "Places")

    # Terrains + sport depuis le RES (source officielle) si match fiable géo-corroboré
    if market is not None and market_index is not None:
        rec = enrich_from_res(rec, market, market_index)

    # Contact : email déterministe (mailto/domaine du site, HTML réel) + nom via l'agent (langage)
    if not rec.get("email") or not rec.get("firstname"):
        site_dom = _site_domain(rec.get("website", ""))
        text, site_email = fetch_site(rec.get("website", ""), site_dom, slug(rec.get("company", "")))
        _set(rec, "email", site_email, "site")            # email extrait du HTML réel (jamais inventé)
        if text:
            c = agent_extract_contact(text, rec.get("company", ""), site_dom or rec.get("domain", ""))
            _set(rec, "firstname", c.get("firstname", ""), "IA-extrait(site)")
            _set(rec, "lastname", c.get("lastname", ""), "IA-extrait(site)")
            _set(rec, "email", c.get("email", ""), "IA-extrait(site)")
            _set(rec, "phone", c.get("phone", ""), "IA-extrait(site)")

    return rec

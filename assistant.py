"""
assistant.py — Agent conversationnel d'acquisition (LECTURE SEULE, cadre Lusser).

L'IA COMPREND la question (copilote) et FORMULE la réponse ; les CHIFFRES sont calculés
par Python depuis les données déjà chargées (RES + clubs) -> jamais hallucinés.
Peut fournir une liste de CIBLES À PROSPECTER (nom, commune, terrains, lien Maps) et, à la
demande, enrichir le CONTACT (téléphone/email) via les mêmes sources que l'import.
AUCUNE écriture, aucune lecture HubSpot via le LLM. Repli déterministe sans clé.
"""
import json
import os
import re

import requests

from copilote import interpret, _load_key, MISTRAL_URL, MISTRAL_MODEL
from pipeline import compute_white_zones, top_targets, _base_commune
from anybuddy_sourcing import slug
from leads_enrich import fetch_google_places, fetch_site, _site_domain
import leads_onboarding as lo

# #3 filtre « +N terrains » / « au moins N terrains » / « N terrains minimum »
_MIN_COURTS_RE = re.compile(
    r"(?:\+|>|plus de|au moins|minimum|min\.?)\s*(\d+)\s*(?:terrains|courts|pistes)"
    r"|(\d+)\s*(?:terrains|courts|pistes)\s*(?:mini(?:mum)?|au moins|\+|ou plus)", re.I)


def _min_courts(question):
    m = _MIN_COURTS_RE.search(question or "")
    return int(m.group(1) or m.group(2) or 0) if m else 0


_DEP_SPECIAL_RE = re.compile(r"\b(2[ab]|97[1-6])\b", re.I)
_DEP_METRO_RE = re.compile(r"\b([1-9]\d)\b")


def _dep_override(question):
    """Département EXPLICITE dans la question (prioritaire sur la résolution floue de lieu du copilote,
    qui prend parfois « blanche » pour une commune). Métropole 10-95 (hors 20=Corse), 2A/2B, DOM 97x.
    Retire d'abord les « N terrains » pour ne pas confondre un nb de terrains avec un dép."""
    q = _MIN_COURTS_RE.sub(" ", (question or "").lower())
    q = re.sub(r"\d+\s*(?:terrains?|courts?|pistes?|clubs?)", " ", q)
    m = _DEP_SPECIAL_RE.search(q)
    if m:
        return m.group(1).upper()
    m = _DEP_METRO_RE.search(q)
    if m:
        n = int(m.group(1))
        if 10 <= n <= 95 and n != 20:
            return str(n)
    return None


def _city_from_cop(cop):
    """Ville réelle citée (pour filtrer à la commune), ou None si le lieu n'est qu'un libellé « dép. XX »."""
    lieu = str(cop.get("lieu") or "").strip()
    if not lieu or lieu.lower().startswith("dép"):
        return None
    return lieu


def compute_facts(question, res_df, mes_clubs):
    """Interprète la question (sports/territoire/ville/#terrains) puis calcule FAITS + CIBLES (chiffres réels)."""
    cop = interpret(question)
    dep = _dep_override(question) or cop["dep"]     # un n° de dép explicite prime sur le lieu résolu
    sports = set(cop["sports"]) if cop["sports"] else None
    minc = _min_courts(question)
    city = _city_from_cop(cop)                       # filtre ville (en plus du département) si une ville est citée

    scope = res_df if not dep else res_df[res_df["dep_code"].astype(str) == str(dep)]
    if sports:
        scope = scope[scope["sports"].map(lambda ss: bool(set(ss) & sports))]

    clubs = mes_clubs[mes_clubs["scope"] == "anybuddy"] if "scope" in mes_clubs else mes_clubs
    if dep:
        clubs = clubs[clubs["dep"].astype(str) == str(dep)]

    if city:                                         # granularité fine : on restreint à la commune-mère
        base = _base_commune(city)
        scoped_city = scope[scope["commune"].map(_base_commune) == base]
        if len(scoped_city):                         # si la ville n'existe pas dans ce périmètre, on ignore le filtre
            scope = scoped_city
            if "commune" in clubs:
                clubs = clubs[clubs["commune"].map(_base_commune) == base]
        else:
            city = None

    wz = compute_white_zones(scope, clubs)
    tgts = top_targets(scope, clubs, wz, n=30)
    if minc and len(tgts):
        tgts = tgts[tgts["courts"] >= minc]           # #3 filtre nb de terrains
    tgts = tgts.head(5)
    targets = [{"nom": t.inst_nom, "commune": t.commune, "dep": str(t.dep_code),
                "terrains": int(t.courts), "maps": t.maps} for t in tgts.itertuples()]

    wz_white = wz[wz["white_zone"]].sort_values("res_courts", ascending=False).head(6) if len(wz) else wz
    zones_communes = [f"{r.commune} ({r.dep_code}, {int(r.res_courts)} terrains)"
                      for r in wz_white.itertuples()] if len(wz_white) else []

    located = int(clubs["geo_status"].isin(["plotted", "approx_commune"]).sum()) if "geo_status" in clubs else 0
    facts = {
        "territoire": (f"{city} (dép {dep})" if city else (f"département {dep}" if dep else "France entière")),
        "sports": (sorted(sports) if sports else "tous les sports"),
        "filtre_terrains_min": (minc or "aucun"),
        "installations_marche": int(len(scope)),
        "terrains_marche": int(scope["courts"].sum()) if len(scope) else 0,
        "clubs_anybuddy_localises": located,
        "zones_blanches": int(wz["white_zone"].sum()) if len(wz) else 0,
        "zones_blanches_communes": zones_communes,     # communes nommées (les plus denses)
        "top_cibles": [f"{x['nom']} — {x['commune']} ({x['terrains']} terrains)" for x in targets],
    }
    return facts, targets, cop


def enrich_targets(targets):
    """#1 : ajoute téléphone/email/site à chaque cible (Places + site). Best-effort, jamais inventé."""
    key = os.getenv("GOOGLE_PLACES_API_KEY")
    for t in targets:
        pl = fetch_google_places(t["nom"], t["commune"], key)
        t["phone"] = pl.get("phone", "")
        t["website"] = pl.get("website", "")
        if t["website"]:
            _text, email = fetch_site(t["website"], _site_domain(t["website"]), slug(t["nom"]))
            t["email"] = email
        else:
            t["email"] = ""
    return targets


def _format_facts(facts):
    cibles = "; ".join(facts["top_cibles"]) or "aucune cible identifiée"
    communes = "; ".join(facts.get("zones_blanches_communes") or []) or "—"
    return (f"**{facts['territoire']}** · sports : {facts['sports']} · "
            f"filtre terrains min : {facts['filtre_terrains_min']}.\n\n"
            f"- Marché RES : **{facts['installations_marche']} installations**, "
            f"{facts['terrains_marche']} terrains\n"
            f"- Clubs Anybuddy localisés : **{facts['clubs_anybuddy_localises']}**\n"
            f"- **Zones blanches : {facts['zones_blanches']}** — {communes}\n"
            f"- Top cibles : {cibles}")


def targets_to_leads(targets, sports=None):
    """Mappe les cibles (installations RES) vers des leads NORMALISÉS (schéma CRM), prêts pour l'aperçu HubSpot.
    Réutilise le nettoyage déterministe de l'import. Le sport vient de la requête si UN SEUL sport est filtré
    (sinon vide -> à compléter par enrichissement RES / humain). Jamais inventé."""
    sport = ""
    if sports and not isinstance(sports, str):
        uniq = sorted(set(sports))
        sport = uniq[0] if len(uniq) == 1 else ""
    recs = []
    for t in targets:
        rec = lo.clean_record({
            "company": t.get("nom", ""),
            "city": t.get("commune", ""),
            "number_of_courts": str(t.get("terrains", "") or ""),
            "phone": t.get("phone", ""),
            "email": t.get("email", ""),
            "website": t.get("website", ""),
            "sport_category": sport,
        })
        rec["dep"] = str(t.get("dep", "") or "")       # utile au contexte zone blanche (justif deal)
        recs.append(rec)
    return recs


def answer(question, res_df, mes_clubs, with_contacts=False):
    """Réponse NL ancrée sur des faits Python + cibles. Retourne (texte, facts, targets)."""
    facts, targets, _cop = compute_facts(question, res_df, mes_clubs)
    if with_contacts and targets:
        targets = enrich_targets(targets)
    key = _load_key()
    if key:
        try:
            system = ("Tu es l'assistant d'acquisition d'Anybuddy (North Star = REMPLISSAGE des créneaux vides). "
                      "Réponds en français en te basant UNIQUEMENT sur les données JSON fournies (faits + cibles). "
                      "Mets en avant EN PRIORITÉ les zones blanches et les cibles à fort potentiel, et "
                      "LISTE les cibles pertinentes fournies (nom, commune, terrains) sans en tronquer une utile. "
                      "N'invente AUCUN chiffre ni club. Reste concis et actionnable. "
                      "Si une donnée manque, dis-le.")
            body = {"model": MISTRAL_MODEL,
                    "messages": [{"role": "system", "content": system},
                                 {"role": "user", "content": json.dumps(
                                     {"question": question, "donnees": facts}, ensure_ascii=False)}],
                    "temperature": 0.2}
            r = requests.post(MISTRAL_URL, headers={"Authorization": f"Bearer {key}"}, json=body, timeout=30)
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"].strip(), facts, targets
        except Exception:
            pass
    return _format_facts(facts), facts, targets

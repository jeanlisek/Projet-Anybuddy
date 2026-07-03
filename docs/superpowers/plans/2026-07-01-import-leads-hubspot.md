# Import leads → enrichissement → écriture HubSpot — Plan d'implémentation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ajouter au cockpit un sas « déposer un fichier de leads hétérogène → normaliser → enrichir (vraies données) → aperçu → créer Company/Deal/Contact dans HubSpot derrière une validation humaine (dry-run par défaut) ».

**Architecture:** 4 nouveaux modules à responsabilité unique (`leads_onboarding` déterministe, `leads_enrich` connecteurs vraies données, `leads_agents` 3 agents Mistral validés Python, `hubspot_write` SEULE frontière d'écriture) + un onglet Streamlit. Réutilise `pipeline.fill_score`, `pipeline.geocode_ban`, `anybuddy_sourcing.slug`, le pattern Mistral de `copilote.py`.

**Tech Stack:** Python 3.9, pandas, requests, streamlit, Mistral (clé existante), HubSpot CRM v3 (token Private App, scopes write vérifiés). Tests = runner maison du repo (`python3 tests/test_X.py`, asserts + `sys.exit`), PAS pytest.

## Global Constraints

- **Écriture HubSpot UNIQUEMENT dans `hubspot_write.py`** (CLAUDE.md #3 : un seul système écrit). Aucun autre module n'écrit.
- **Dry-run ON par défaut** : `create_lead(rec, dry_run=True)` ne fait AUCUN POST/PATCH.
- **Jamais de donnée inventée** (CLAUDE.md #4) : tout champ enrichi porte une source ; l'agent contact ne retient un email que s'il figure littéralement dans la source.
- **Géocodage = BAN** (réutiliser `pipeline.geocode_ban`), jamais Nominatim.
- **Provider IA = Mistral** ; repli déterministe si pas de `MISTRAL_API_KEY`.
- **Phase deal** = `appointmentscheduled` (Qualify Club Fit), pipeline `default` ; **tier Hot** → `hs_priority="high"` ; Deal créé pour **Hot uniquement**.
- **Dédup** = signaler & ignorer (pas d'upsert).
- **Sports** = 7 valeurs Anybuddy (`anybuddy_sourcing.ANYBUDDY_SPORTS`).
- **Style tests** : fichier `tests/test_*.py` avec fonctions `test_*`, asserts nus, bloc `__main__` qui itère et `sys.exit(1 if failed else 0)` (copier le motif de `tests/test_sourcing.py`).
- **Repo non git** : remplacer chaque « commit » par un **Checkpoint** = relancer toutes les suites. (Optionnel : `git init` pour réactiver les commits.)
- **Clés** : `MISTRAL_API_KEY` (existe), `GOOGLE_PLACES_API_KEY` (optionnelle, dégradé propre si absente), `HUBSPOT_TOKEN` (scopes write vérifiés).

---

## File Structure

| Fichier | Responsabilité |
|---|---|
| `leads_onboarding.py` (créer) | Déterministe : `read_file`, `map_columns`, `clean_record`, `completeness`, `route` + constantes schéma/synonymes |
| `leads_agents.py` (créer) | 3 agents Mistral + validation Python + replis déterministes |
| `leads_enrich.py` (créer) | Connecteurs vraies données (BAN, Recherche-entreprises, Google Places, texte site) + `enrich_lead` + provenance |
| `hubspot_write.py` (créer) | SEULE écriture : `search_existing`, `build_payloads`, `create_lead(dry_run)`, `read_back` |
| `app.py` (modifier) | Onglet « 📥 Import leads » : upload → aperçu éditable → Valider |
| `CLAUDE.md` (modifier) | Hors-scope mis à jour (import devient in-scope, frontière `hubspot_write.py`) |
| `.env.example` (modifier) | Ajouter `GOOGLE_PLACES_API_KEY` + rappel scopes write |
| `tests/test_leads_onboarding.py` (créer) | mapping/nettoyage/complétude/routage offline |
| `tests/test_leads_agents.py` (créer) | validation des 3 agents (mockés) |
| `tests/test_leads_enrich.py` (créer) | parsing connecteurs + dégradé offline |
| `tests/test_hubspot_write.py` (créer) | `build_payloads` pur + `create_lead(dry_run)` n'écrit rien |

---

## Task 1 : `leads_onboarding.py` — normalisation déterministe

**Files:**
- Create: `leads_onboarding.py`
- Test: `tests/test_leads_onboarding.py`

**Interfaces:**
- Consumes: `anybuddy_sourcing.slug`, `anybuddy_sourcing.ANYBUDDY_SPORTS`
- Produces:
  - `TARGET_FIELDS: list[str]`
  - `map_columns(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]` (df recolonné au schéma + `{col_origine: champ|None}`)
  - `clean_record(row: dict) -> dict`
  - `completeness(rec: dict) -> int`
  - `route(rec: dict) -> str` (`"pret"|"a_enrichir"|"a_verifier"`)
  - `read_file(uploaded) -> pd.DataFrame`

- [ ] **Step 1 : Écrire les tests qui échouent**

```python
# tests/test_leads_onboarding.py
"""Tests offline de leads_onboarding (mapping/nettoyage/complétude/routage)."""
import os
import sys
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from leads_onboarding import map_columns, clean_record, completeness, route  # noqa: E402


def test_map_columns_synonyms():
    df = pd.DataFrame(columns=["Nom du club", "Mail", "Tel", "Discipline", "Nb terrains", "Ville"])
    mapped, report = map_columns(df)
    assert report["Nom du club"] == "company"
    assert report["Mail"] == "email"
    assert report["Tel"] == "phone"
    assert report["Discipline"] == "sport_category"
    assert report["Nb terrains"] == "number_of_courts"
    assert report["Ville"] == "city"
    assert "company" in mapped.columns and "email" in mapped.columns


def test_clean_email_lowercase_deaccent():
    rec = clean_record({"email": "Camille.Fournié@PADEL-ATTITUDE.FR"})
    assert rec["email"] == "camille.fournie@padel-attitude.fr"


def test_clean_phone_to_plus33():
    assert clean_record({"phone": "06 12 34 56 78"})["phone"] == "+33612345678"
    assert clean_record({"phone": "01.23.45.67.89"})["phone"] == "+33123456789"


def test_clean_domain_from_email_then_site_then_slug():
    assert clean_record({"email": "a@club.fr"})["domain"] == "club.fr"
    assert clean_record({"website": "https://www.lesmash.fr/contact"})["domain"] == "lesmash.fr"
    assert clean_record({"company": "Le Smash"})["domain"] == "le-smash"


def test_clean_sport_normalized_to_anybuddy():
    assert clean_record({"sport_category": "padel"})["sport_category"] == "Padel"
    assert clean_record({"sport_category": "foot"})["sport_category"] == "Foot 5"
    assert clean_record({"sport_category": "yoga"})["sport_category"] == ""   # hors catalogue -> vide


def test_clean_splits_contact_name():
    rec = clean_record({"_contact_name": "Camille Fournier"})
    assert rec["firstname"] == "Camille" and rec["lastname"] == "Fournier"


def test_completeness_and_route():
    full = {"company": "X", "email": "a@x.fr", "domain": "x.fr", "phone": "+33...",
            "city": "Lyon", "sport_category": "Padel", "number_of_courts": "6"}
    assert completeness(full) == 100
    assert route(full) == "pret"
    assert route({"company": "X", "email": "", "city": "Lyon"}) == "a_enrichir"
    assert route({"company": "", "email": ""}) == "a_verifier"


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t(); print(f"  PASS  {t.__name__}")
        except AssertionError as e:
            failed += 1; print(f"  FAIL  {t.__name__} -> {e!r}")
        except Exception as e:
            failed += 1; print(f"  ERROR {t.__name__} -> {e!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} tests OK")
    sys.exit(1 if failed else 0)
```

- [ ] **Step 2 : Lancer le test, vérifier l'échec**

Run: `python3 tests/test_leads_onboarding.py`
Expected: ERROR (ModuleNotFoundError: leads_onboarding).

- [ ] **Step 3 : Implémenter `leads_onboarding.py`**

```python
"""
leads_onboarding.py — Sas de normalisation déterministe d'un fichier de leads hétérogène.

Porte la logique du Flow2 n8n (mapping synonymes -> nettoyage -> complétude -> routage),
en Python, SANS IA et SANS réseau (l'enrichissement et l'IA sont dans d'autres modules).
Aucune donnée inventée : on ne fait que normaliser ce qui est fourni.
"""
import io
import re
import unicodedata

import pandas as pd

from anybuddy_sourcing import slug, ANYBUDDY_SPORTS

# Schéma cible (colonnes CRM). firstname/lastname/email = côté Contact ; le reste = Company.
TARGET_FIELDS = ["company", "domain", "website", "phone", "sport_category",
                 "number_of_courts", "current_booking_system", "city", "address",
                 "zip", "firstname", "lastname", "email"]

# Synonymes d'en-têtes -> champ cible (comparés en slug). "_contact_name" est scindé au nettoyage.
SYNONYMS = {
    "company": ["nom", "club", "raison sociale", "etablissement", "societe", "company", "name", "nom du club"],
    "email": ["mail", "e mail", "email", "courriel"],
    "phone": ["tel", "telephone", "portable", "mobile", "phone"],
    "number_of_courts": ["terrains", "nb terrains", "nombre de terrains", "courts", "pistes"],
    "sport_category": ["sport", "discipline", "activite"],
    "current_booking_system": ["logiciel", "outil de resa", "plateforme", "booking", "reservation"],
    "city": ["ville", "commune", "city"],
    "address": ["adresse", "rue", "address"],
    "zip": ["cp", "code postal", "zip", "postcode"],
    "website": ["site", "site web", "website", "url", "web"],
    "firstname": ["prenom", "first name", "firstname"],
    "lastname": ["last name", "lastname", "nom de famille"],
    "_contact_name": ["responsable", "contact", "gerant", "dirigeant"],
}
_SYN_BY_SLUG = {slug(s): field for field, syns in SYNONYMS.items() for s in syns}

# Synonymes sport -> sport Anybuddy (repris de copilote.SPORT_SYNONYMS, en slug).
_SPORT_SYN = {
    "tennis": "Tennis", "padel": "Padel", "badminton": "Badminton", "bad": "Badminton",
    "squash": "Squash", "basket": "Basket", "basketball": "Basket",
    "beach": "Beach volley", "volley": "Beach volley", "beachvolley": "Beach volley",
    "foot": "Foot 5", "foot5": "Foot 5", "futsal": "Foot 5", "football": "Foot 5", "five": "Foot 5",
}

# Valeurs autorisées current_booking_system (rabattu ; valeurs exactes HubSpot à confirmer via get_properties).
_BOOKING_SYN = {
    "aucun": "Aucun (papier/Excel)", "papier": "Aucun (papier/Excel)", "excel": "Aucun (papier/Excel)",
    "tenup": "Ten'Up (FFT)", "ten up": "Ten'Up (FFT)", "fft": "Ten'Up (FFT)",
    "ballejaune": "BalleJaune", "balle jaune": "BalleJaune",
}

KEY_FIELDS = ["company", "email", "domain", "phone", "city", "sport_category", "number_of_courts"]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def read_file(uploaded):
    """Lit un CSV (séparateur ; ou ,) ou un Excel en DataFrame de chaînes."""
    name = getattr(uploaded, "name", "") or ""
    data = uploaded.read() if hasattr(uploaded, "read") else uploaded
    if name.lower().endswith((".xlsx", ".xls")):
        return pd.read_excel(io.BytesIO(data), dtype=str).fillna("")
    text = data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else data
    sep = ";" if text.splitlines()[0].count(";") >= text.splitlines()[0].count(",") else ","
    return pd.read_csv(io.StringIO(text), sep=sep, dtype=str).fillna("")


def map_columns(df):
    """Recolonne le DataFrame au schéma cible via la table de synonymes.
    Retourne (df_mappé, rapport {col_origine: champ|None}). Colonnes non résolues -> None (agent #1)."""
    report = {}
    rename = {}
    for col in df.columns:
        field = _SYN_BY_SLUG.get(slug(col))
        report[col] = field
        if field:
            rename[col] = field
    mapped = df.rename(columns=rename)
    keep = [c for c in mapped.columns if c in TARGET_FIELDS or c == "_contact_name"]
    return mapped[keep].copy(), report


def _deaccent(s):
    s = unicodedata.normalize("NFD", str(s or ""))
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _domain_from(value):
    v = str(value or "").strip().lower()
    v = re.sub(r"^https?://", "", v).split("/")[0]
    return re.sub(r"^www\.", "", v)


def clean_record(row):
    """Normalise un enregistrement : email (minuscule+désaccent), tél (+33), domaine, sport, booking,
    scission du nom de contact. Ne crée jamais de valeur — seulement nettoie l'existant."""
    rec = {f: str(row.get(f, "") or "").strip() for f in TARGET_FIELDS}

    # email : minuscule + désaccent (clé HubSpot)
    if row.get("email"):
        rec["email"] = _deaccent(str(row["email"]).strip().lower())

    # téléphone -> +33
    digits = re.sub(r"\D", "", str(row.get("phone", "")))
    if digits:
        if digits.startswith("33"):
            rec["phone"] = "+" + digits
        elif digits.startswith("0"):
            rec["phone"] = "+33" + digits[1:]
        else:
            rec["phone"] = "+33" + digits

    # nom de contact "Prénom Nom" -> firstname/lastname
    if row.get("_contact_name") and not (rec["firstname"] or rec["lastname"]):
        parts = str(row["_contact_name"]).split()
        if parts:
            rec["firstname"] = parts[0]
            rec["lastname"] = " ".join(parts[1:])

    # sport -> valeur Anybuddy exacte
    sp = slug(rec["sport_category"]).replace("-", "")
    rec["sport_category"] = _SPORT_SYN.get(sp, "") if rec["sport_category"] else ""

    # booking -> valeur autorisée
    bk = slug(rec["current_booking_system"]).replace("-", " ")
    if rec["current_booking_system"]:
        rec["current_booking_system"] = _BOOKING_SYN.get(bk, "Autre")

    # domaine : email > site web > slug(nom)
    if rec["email"] and "@" in rec["email"]:
        rec["domain"] = rec["email"].split("@", 1)[1]
    elif rec["website"]:
        rec["domain"] = _domain_from(rec["website"])
    elif rec["company"]:
        rec["domain"] = slug(rec["company"])

    return rec


def completeness(rec):
    """% de champs clés remplis (company, email, domain, phone, city, sport, terrains)."""
    filled = sum(1 for f in KEY_FIELDS if str(rec.get(f, "")).strip())
    return round(filled / len(KEY_FIELDS) * 100)


def route(rec):
    """Routage : à vérifier (ni email ni société) / prêt (100%) / à enrichir (récupérable)."""
    if not str(rec.get("company", "")).strip() and not str(rec.get("email", "")).strip():
        return "a_verifier"
    return "pret" if completeness(rec) == 100 else "a_enrichir"
```

- [ ] **Step 4 : Lancer le test, vérifier le succès**

Run: `python3 tests/test_leads_onboarding.py`
Expected: `7/7 tests OK`.

- [ ] **Step 5 : Checkpoint** — relancer toutes les suites :
Run: `for t in test_sourcing test_pipeline test_copilote test_geo test_leads_onboarding; do python3 tests/$t.py >/dev/null && echo "$t OK" || echo "$t FAIL"; done`
Expected: tout OK.

---

## Task 2 : `leads_agents.py` — 3 agents Mistral validés (Lusser)

**Files:**
- Create: `leads_agents.py`
- Test: `tests/test_leads_agents.py`

**Interfaces:**
- Consumes: pattern Mistral de `copilote.py` (`_load_key`, requests), `leads_onboarding.TARGET_FIELDS`, `leads_onboarding.EMAIL_RE`
- Produces:
  - `agent_map_columns(headers: list, sample_rows: list) -> dict` (`{col: champ|None}`, champs validés)
  - `agent_extract_contact(text: str, club_name: str, domain: str) -> dict` (`{firstname,lastname,email,phone}`, email validé+présent dans `text`)
  - `agent_deal_rationale(breakdown: dict) -> str`

- [ ] **Step 1 : Écrire les tests qui échouent**

```python
# tests/test_leads_agents.py
"""Tests offline des agents (validation Lusser ; sans réseau via repli déterministe)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import leads_agents as A  # noqa: E402


def test_validate_mapping_drops_unknown_field():
    out = A._validate_mapping({"Colonne X": "company", "Colonne Y": "inexistant", "Z": "email"})
    assert out["Colonne X"] == "company"
    assert out["Z"] == "email"
    assert out["Colonne Y"] is None          # champ hors schéma -> rejeté


def test_extract_contact_keeps_email_only_if_in_source():
    text = "Contactez Camille Fournier au 06 12 34 56 78, camille@padel-attitude.fr"
    # simulate LLM proposing a HALLUCINATED email absent du texte -> doit être vidé
    proposed = {"firstname": "Camille", "lastname": "Fournier",
                "email": "invente@autre.fr", "phone": "06 12 34 56 78"}
    out = A._validate_contact(proposed, text)
    assert out["email"] == ""                 # absent du texte -> rejeté (anti-hallucination)
    assert out["phone"] == "+33612345678"
    # email réellement présent -> conservé
    out2 = A._validate_contact({"email": "camille@padel-attitude.fr"}, text)
    assert out2["email"] == "camille@padel-attitude.fr"


def test_deal_rationale_fallback_uses_numbers():
    s = A._rationale_fallback({"courts": 8, "booking": "Aucun (papier/Excel)",
                               "sport": "Padel", "score": 70, "tier": "Hot"})
    assert "8" in s and ("Padel" in s)
    assert len(s) <= 280


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t(); print(f"  PASS  {t.__name__}")
        except AssertionError as e:
            failed += 1; print(f"  FAIL  {t.__name__} -> {e!r}")
        except Exception as e:
            failed += 1; print(f"  ERROR {t.__name__} -> {e!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} tests OK")
    sys.exit(1 if failed else 0)
```

- [ ] **Step 2 : Lancer le test, vérifier l'échec**

Run: `python3 tests/test_leads_agents.py`
Expected: ERROR (module/_validate_* absents).

- [ ] **Step 3 : Implémenter `leads_agents.py`**

```python
"""
leads_agents.py — 3 agents Mistral (LECTURE/LANGAGE SEULEMENT), forme Lusser.
Mistral PROPOSE -> Python VALIDE -> l'app applique. Repli déterministe si pas de clé.
Aucun agent n'écrit ni ne va chercher de la donnée : ils traitent du texte déjà récupéré.
"""
import json
import re

import requests

from copilote import _load_key, MISTRAL_URL, MISTRAL_MODEL
from leads_onboarding import TARGET_FIELDS, EMAIL_RE

_PHONE_RE = re.compile(r"(?:\+33|0)\s?[1-9](?:[\s.]?\d{2}){4}")


def _ask_mistral(system, user):
    key = _load_key()
    if not key:
        return None
    try:
        body = {"model": MISTRAL_MODEL,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}],
                "response_format": {"type": "json_object"}, "temperature": 0}
        r = requests.post(MISTRAL_URL, headers={"Authorization": f"Bearer {key}"},
                          json=body, timeout=30)
        r.raise_for_status()
        return json.loads(r.json()["choices"][0]["message"]["content"])
    except Exception:
        return None


# --- Agent #1 : mapping de secours ---------------------------------------
def _validate_mapping(parsed):
    """Ne garde que les champs du schéma cible ; tout le reste -> None."""
    allowed = set(TARGET_FIELDS) | {"_contact_name"}
    return {k: (v if v in allowed else None) for k, v in (parsed or {}).items()}


def agent_map_columns(headers, sample_rows):
    system = ("Tu mappes des en-têtes de colonnes vers un schéma CRM. Réponds en JSON "
              '{"<entete>": "<champ>|null}. Champs autorisés UNIQUEMENT : '
              + ", ".join(TARGET_FIELDS) + ", _contact_name. "
              "Si une colonne ne correspond à aucun champ, mets null. N'invente aucun champ.")
    user = json.dumps({"headers": headers, "sample_rows": sample_rows}, ensure_ascii=False)
    return _validate_mapping(_ask_mistral(system, user) or {})


# --- Agent #2 : extraction contact ---------------------------------------
def _normalize_phone(raw):
    digits = re.sub(r"\D", "", str(raw or ""))
    if not digits:
        return ""
    if digits.startswith("33"):
        return "+" + digits
    if digits.startswith("0"):
        return "+33" + digits[1:]
    return "+33" + digits if len(digits) == 9 else ""


def _validate_contact(proposed, source_text):
    """Anti-hallucination : on ne garde un email/tél QUE s'il figure dans le texte source."""
    p = proposed or {}
    src = source_text or ""
    email = str(p.get("email") or "").strip().lower()
    if not (EMAIL_RE.match(email) and email in src.lower()):
        email = ""
    phone_raw = str(p.get("phone") or "")
    phone = _normalize_phone(phone_raw) if re.sub(r"\D", "", phone_raw) and re.sub(r"\D", "", phone_raw) in re.sub(r"\D", "", src) else ""
    return {"firstname": str(p.get("firstname") or "").strip(),
            "lastname": str(p.get("lastname") or "").strip(),
            "email": email, "phone": phone}


def agent_extract_contact(text, club_name, domain):
    if not text or not text.strip():
        return {"firstname": "", "lastname": "", "email": "", "phone": ""}
    system = ("Extrait les coordonnées du gérant/contact d'un club depuis le TEXTE fourni. "
              'Réponds en JSON {"firstname","lastname","email","phone"}. '
              "RÈGLE ABSOLUE : n'extrais QUE ce qui est présent littéralement dans le texte. "
              "Si une info est absente, mets une chaîne vide. N'invente JAMAIS d'email ni de téléphone.")
    user = json.dumps({"club": club_name, "domain": domain, "text": text[:6000]}, ensure_ascii=False)
    parsed = _ask_mistral(system, user)
    if parsed is None:                       # repli déterministe : regex sur le texte réel
        m = EMAIL_RE_SEARCH(text, domain)
        ph = _PHONE_RE.search(text)
        parsed = {"email": m, "phone": ph.group(0) if ph else ""}
    return _validate_contact(parsed, text)


def EMAIL_RE_SEARCH(text, domain):
    """Premier email du texte (préfère le domaine du club s'il y est)."""
    found = re.findall(r"[^@\s]+@[^@\s]+\.[^@\s]+", text or "")
    for e in found:
        if domain and e.lower().endswith("@" + domain.lower()):
            return e.lower()
    return found[0].lower() if found else ""


# --- Agent #3 : justification du deal ------------------------------------
def _rationale_fallback(b):
    need = "aucune réservation en ligne (besoin de remplissage maximal)" \
        if str(b.get("booking", "")).lower().startswith("aucun") else f"logiciel actuel : {b.get('booking') or 'inconnu'}"
    return (f"{b.get('courts', '?')} terrains, {need}, sport {b.get('sport', '?')} "
            f"→ score {b.get('score', '?')} = {b.get('tier', '?')} : fort potentiel de créneaux à remplir, "
            f"à qualifier en priorité.")


def agent_deal_rationale(breakdown):
    system = ("Rédige en 1 à 2 phrases la justification stratégique du potentiel d'un club, "
              "en t'appuyant UNIQUEMENT sur les chiffres fournis (terrains, logiciel, sport, score). "
              'Réponds en JSON {"rationale": "..."}. N\'ajoute aucun chiffre absent des données.')
    parsed = _ask_mistral(system, json.dumps(breakdown, ensure_ascii=False))
    if parsed and str(parsed.get("rationale") or "").strip():
        return str(parsed["rationale"]).strip()[:280]
    return _rationale_fallback(breakdown)
```

- [ ] **Step 4 : Lancer le test, vérifier le succès**

Run: `python3 tests/test_leads_agents.py`
Expected: `3/3 tests OK`. (Sans `MISTRAL_API_KEY`, `_ask_mistral` renvoie None → on teste validation + repli, ce qui est le but.)

- [ ] **Step 5 : Checkpoint** — `for t in test_sourcing test_pipeline test_copilote test_geo test_leads_onboarding test_leads_agents; do python3 tests/$t.py >/dev/null && echo "$t OK" || echo "$t FAIL"; done`

---

## Task 3 : `leads_enrich.py` — connecteurs vraies données + provenance

**Files:**
- Create: `leads_enrich.py`
- Test: `tests/test_leads_enrich.py`

**Interfaces:**
- Consumes: `pipeline.geocode_ban`, `leads_agents.agent_extract_contact`, requests
- Produces:
  - `enrich_lead(rec: dict, places_key: str|None=None) -> dict` (complète champs vides + `rec["_sources"]`)
  - `fetch_recherche_entreprises(name, city) -> dict`
  - `fetch_google_places(name, city, key) -> dict`
  - `fetch_site_text(url) -> str`

- [ ] **Step 1 : Écrire les tests qui échouent**

```python
# tests/test_leads_enrich.py
"""Tests offline de leads_enrich : parsing + dégradé sans réseau/clé."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import leads_enrich as E  # noqa: E402


def test_parse_places_details():
    payload = {"result": {"formatted_phone_number": "01 23 45 67 89",
                          "website": "https://club.fr", "name": "Club"}}
    out = E._parse_places(payload)
    assert out["phone"] == "+33123456789"
    assert out["website"] == "https://club.fr"


def test_parse_recherche_entreprises():
    payload = {"results": [{"nom_complet": "PADEL ATTITUDE", "siren": "123456789",
                            "siege": {"code_postal": "44000", "libelle_commune": "NANTES",
                                      "adresse": "1 RUE X 44000 NANTES"}}]}
    out = E._parse_sirene(payload)
    assert out["zip"] == "44000" and out["city"].lower() == "nantes"


def test_enrich_lead_no_network_is_graceful(monkeypatch=None):
    # Sans clé Places + connecteurs coupés -> ne lève pas, renvoie le rec + _sources.
    rec = {"company": "Le Smash", "city": "Lyon", "domain": "lesmash.fr",
           "email": "", "phone": "", "address": "", "zip": "", "website": ""}
    orig = (E.geocode_ban, E.fetch_recherche_entreprises, E.fetch_google_places, E.fetch_site_text)
    try:
        E.geocode_ban = lambda q: (None, None, None, None, None)
        E.fetch_recherche_entreprises = lambda *a, **k: {}
        E.fetch_google_places = lambda *a, **k: {}
        E.fetch_site_text = lambda *a, **k: ""
        out = E.enrich_lead(rec, places_key=None)
        assert "_sources" in out
        assert out["company"] == "Le Smash"
    finally:
        E.geocode_ban, E.fetch_recherche_entreprises, E.fetch_google_places, E.fetch_site_text = orig


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t(); print(f"  PASS  {t.__name__}")
        except AssertionError as e:
            failed += 1; print(f"  FAIL  {t.__name__} -> {e!r}")
        except Exception as e:
            failed += 1; print(f"  ERROR {t.__name__} -> {e!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} tests OK")
    sys.exit(1 if failed else 0)
```

- [ ] **Step 2 : Lancer le test, vérifier l'échec**

Run: `python3 tests/test_leads_enrich.py`
Expected: ERROR (module absent).

- [ ] **Step 3 : Implémenter `leads_enrich.py`**

```python
"""
leads_enrich.py — Enrichissement par de VRAIES sources (LECTURE SEULE), avec provenance.
Sources : BAN (adresse/GPS), API Recherche-entreprises (SIRENE), Google Places (clé optionnelle),
texte du site (pour l'agent contact). Jamais d'invention : un champ sans source reste vide.
"""
import re

import requests

from pipeline import geocode_ban
from leads_agents import agent_extract_contact

RECHERCHE_ENTREPRISES = "https://recherche-entreprises.api.gouv.fr/search"
PLACES_FIND = "https://maps.googleapis.com/maps/api/place/findplacefromtext/json"
PLACES_DETAILS = "https://maps.googleapis.com/maps/api/place/details/json"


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
    try:
        q = " ".join(x for x in [name, city] if x)
        r = requests.get(RECHERCHE_ENTREPRISES, params={"q": q, "page": 1, "per_page": 1}, timeout=20)
        if r.status_code == 200:
            return _parse_sirene(r.json())
    except (requests.RequestException, ValueError):
        pass
    return {}


def _parse_places(payload):
    res = (payload or {}).get("result") or {}
    return {"phone": _phone_plus33(res.get("formatted_phone_number")),
            "website": res.get("website") or ""}


def fetch_google_places(name, city, key):
    if not key:
        return {}
    try:
        q = " ".join(x for x in [name, city] if x)
        f = requests.get(PLACES_FIND, params={"input": q, "inputtype": "textquery",
                         "fields": "place_id", "key": key}, timeout=20).json()
        cands = f.get("candidates") or []
        if not cands:
            return {}
        pid = cands[0]["place_id"]
        d = requests.get(PLACES_DETAILS, params={"place_id": pid,
                         "fields": "formatted_phone_number,website,name", "key": key}, timeout=20).json()
        return _parse_places(d)
    except (requests.RequestException, ValueError, KeyError):
        return {}


def fetch_site_text(url):
    if not url:
        return ""
    try:
        u = url if url.startswith("http") else "https://" + url
        r = requests.get(u, timeout=15, headers={"User-Agent": "AnybuddyCockpit/1.0"})
        if r.status_code == 200:
            text = re.sub(r"<[^>]+>", " ", r.text)        # strip HTML grossier
            return re.sub(r"\s+", " ", text)[:8000]
    except requests.RequestException:
        pass
    return ""


def _set(rec, field, value, source):
    """Ne remplit que si vide et valeur non vide ; trace la source."""
    if value and not str(rec.get(field, "")).strip():
        rec[field] = value
        rec.setdefault("_sources", {})[field] = source


def enrich_lead(rec, places_key=None):
    """Complète les champs vides depuis les vraies sources, avec provenance. Best-effort, non bloquant."""
    rec = dict(rec)
    rec.setdefault("_sources", {})

    # BAN : adresse/CP/ville depuis l'adresse ou la ville
    query = (rec.get("address") or "").strip() or (rec.get("city") or "").strip()
    if query:
        lat, lon, prec, commune, dep = geocode_ban(query)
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

    # Contact (agent #2) sur le texte réel du site
    if not rec.get("email") or not rec.get("firstname"):
        text = fetch_site_text(rec.get("website", ""))
        if text:
            c = agent_extract_contact(text, rec.get("company", ""), rec.get("domain", ""))
            _set(rec, "firstname", c.get("firstname", ""), "IA-extrait(site)")
            _set(rec, "lastname", c.get("lastname", ""), "IA-extrait(site)")
            _set(rec, "email", c.get("email", ""), "IA-extrait(site)")
            _set(rec, "phone", c.get("phone", ""), "IA-extrait(site)")

    return rec
```

- [ ] **Step 4 : Lancer le test, vérifier le succès**

Run: `python3 tests/test_leads_enrich.py`
Expected: `3/3 tests OK`.

- [ ] **Step 5 : Checkpoint** — relancer toutes les suites (ajouter `test_leads_enrich`).

---

## Task 4 : `hubspot_write.py` — frontière d'écriture (dédup, payloads, dry-run, read-back)

**Files:**
- Create: `hubspot_write.py`
- Test: `tests/test_hubspot_write.py`

**Interfaces:**
- Consumes: `pipeline._load_token`, `pipeline.fill_score`, `pipeline.parse_club_sports`, requests
- Produces:
  - `build_payloads(rec: dict) -> dict` (`{"company":{...}, "deal":{...}|None, "contact":{...}|None, "tier":str}`) — PUR
  - `search_existing(domain, name) -> dict|None`
  - `create_lead(rec: dict, dry_run: bool=True) -> dict` (rapport ; dry_run=True n'écrit RIEN)

- [ ] **Step 1 : Écrire les tests qui échouent**

```python
# tests/test_hubspot_write.py
"""Tests offline de hubspot_write : payloads purs + dry-run n'écrit rien."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import hubspot_write as W  # noqa: E402


def test_build_payloads_hot_creates_deal_at_qualify():
    rec = {"company": "Padel Attitude", "domain": "padel-attitude.fr",
           "sport_category": "Padel", "number_of_courts": "8",
           "current_booking_system": "Aucun (papier/Excel)", "city": "Nantes",
           "email": "camille@padel-attitude.fr", "firstname": "Camille", "lastname": "Fournier"}
    p = W.build_payloads(rec)
    assert p["tier"] == "Hot"
    assert p["deal"]["properties"]["dealstage"] == "appointmentscheduled"
    assert p["deal"]["properties"]["pipeline"] == "default"
    assert p["deal"]["properties"]["hs_priority"] == "high"
    assert p["company"]["properties"]["name"] == "Padel Attitude"
    assert p["contact"]["properties"]["email"] == "camille@padel-attitude.fr"


def test_build_payloads_warm_has_no_deal():
    rec = {"company": "Petit Club", "domain": "petit.fr", "sport_category": "Tennis",
           "number_of_courts": "2", "current_booking_system": "Ten'Up (FFT)", "city": "Lyon"}
    p = W.build_payloads(rec)
    assert p["tier"] in ("Warm", "Cold")
    assert p["deal"] is None


def test_create_lead_dry_run_writes_nothing():
    rec = {"company": "Padel Attitude", "domain": "padel-attitude.fr", "sport_category": "Padel",
           "number_of_courts": "8", "current_booking_system": "Aucun (papier/Excel)", "city": "Nantes"}
    orig = (W.requests.post, W.requests.patch, W.search_existing)

    def boom(*a, **k):
        raise AssertionError("dry-run NE DOIT PAS écrire")
    try:
        W.requests.post = boom
        W.requests.patch = boom
        W.search_existing = lambda *a, **k: None    # pas de doublon, pas de réseau
        rep = W.create_lead(rec, dry_run=True)
        assert rep["dry_run"] is True
        assert rep["would_create"]["company"] is True
        assert rep["would_create"]["deal"] is True   # Hot
    finally:
        W.requests.post, W.requests.patch, W.search_existing = orig


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t(); print(f"  PASS  {t.__name__}")
        except AssertionError as e:
            failed += 1; print(f"  FAIL  {t.__name__} -> {e!r}")
        except Exception as e:
            failed += 1; print(f"  ERROR {t.__name__} -> {e!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} tests OK")
    sys.exit(1 if failed else 0)
```

- [ ] **Step 2 : Lancer le test, vérifier l'échec**

Run: `python3 tests/test_hubspot_write.py`
Expected: ERROR (module absent).

- [ ] **Step 3 : Implémenter `hubspot_write.py`**

```python
"""
hubspot_write.py — UNIQUE frontière d'écriture HubSpot (CLAUDE.md #3).
Aucun autre module n'écrit. Cadre Lusser : appelé seulement depuis le bouton Valider de l'UI,
après aperçu humain. dry_run=True (défaut) ne fait AUCUN appel d'écriture.
Dédup = signaler & ignorer. read-back = relecture de la fiche créée.
"""
import requests

from pipeline import _load_token, fill_score, parse_club_sports

BASE = "https://api.hubapi.com/crm/v3/objects"
DEAL_PIPELINE = "default"
DEAL_STAGE_ENTRY = "appointmentscheduled"          # Qualify Club Fit
PRIORITY = {"Hot": "high", "Warm": "medium", "Cold": "low"}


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

    contact = None
    if str(rec.get("email", "")).strip() or str(rec.get("firstname", "")).strip():
        contact = {"properties": {k: v for k, v in {
            "email": rec.get("email", ""), "firstname": rec.get("firstname", ""),
            "lastname": rec.get("lastname", ""), "phone": rec.get("phone", ""),
        }.items() if str(v).strip()}}

    deal = None
    if tier == "Hot":
        deal = {"properties": {"dealname": rec.get("company", "") or "Nouveau club",
                               "pipeline": DEAL_PIPELINE, "dealstage": rec.get("_deal_stage") or DEAL_STAGE_ENTRY,
                               "hs_priority": PRIORITY["Hot"]}}

    return {"company": {"properties": company_props}, "deal": deal, "contact": contact,
            "tier": tier, "score": score}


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


def create_lead(rec, dry_run=True):
    """Crée Company [+ Deal Hot] [+ Contact] avec dédup et read-back. dry_run=True n'écrit RIEN."""
    p = build_payloads(rec)
    existing = search_existing(rec.get("domain", ""), rec.get("company", ""))
    report = {"company": rec.get("company", ""), "tier": p["tier"], "dry_run": dry_run,
              "duplicate": bool(existing), "created": {}, "errors": [],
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
                requests.put(f"{BASE}/companies/{cid}/associations/contacts/{ctid}/"
                             "company_to_contact", headers=_headers(), timeout=30)
                report["created"]["contact"] = {"id": ctid, "read_back": _read_back("contacts", ctid)}

        if p["deal"]:
            rd = requests.post(f"{BASE}/deals", headers=_headers(), json=p["deal"], timeout=30)
            if rd.status_code in (200, 201):
                did = rd.json()["id"]
                requests.put(f"{BASE}/companies/{cid}/associations/deals/{did}/"
                             "company_to_deal", headers=_headers(), timeout=30)
                report["created"]["deal"] = {"id": did, "read_back": _read_back("deals", did)}
    except requests.RequestException as e:
        report["errors"].append(str(e))
    return report
```

> Note d'implémentation : les libellés d'associations par défaut (`company_to_contact`, `company_to_deal`) sont les types v3 standard. Si le portail renvoie une erreur d'association, utiliser l'endpoint `/crm/v4/objects/.../associations/default/...`. À vérifier sur la 1ʳᵉ écriture réelle (un seul lead test).

- [ ] **Step 4 : Lancer le test, vérifier le succès**

Run: `python3 tests/test_hubspot_write.py`
Expected: `3/3 tests OK`.

- [ ] **Step 5 : Checkpoint** — relancer toutes les suites.

---

## Task 5 : onglet « 📥 Import leads » dans `app.py`

**Files:**
- Modify: `app.py` (ajouter un onglet dans la liste `st.tabs([...])` et son bloc `with`)

**Interfaces:**
- Consumes: `leads_onboarding`, `leads_enrich.enrich_lead`, `hubspot_write.create_lead`, `os`/`streamlit`/`pandas` déjà importés

- [ ] **Step 1 : Ajouter l'import en tête de `app.py`** (après `import geo`)

```python
import leads_onboarding as lo
from leads_enrich import enrich_lead
from hubspot_write import create_lead
```

- [ ] **Step 2 : Ajouter l'onglet à la barre `st.tabs`**

Modifier la ligne :
```python
tab_map, tab_wz, tab_targets, tab_data = st.tabs(
    ["🗺️  Carte", "⬜  Zones blanches", "🎯  Top cibles", "🗂️  Données"])
```
en :
```python
tab_map, tab_wz, tab_targets, tab_data, tab_import = st.tabs(
    ["🗺️  Carte", "⬜  Zones blanches", "🎯  Top cibles", "🗂️  Données", "📥  Import leads"])
```

- [ ] **Step 3 : Ajouter le bloc de l'onglet à la fin de `app.py`**

```python
# ---- Onglet Import leads -----------------------------------------------------
with tab_import:
    st.markdown("<div class='section-title'>Importer un fichier de leads → enrichir → créer dans HubSpot</div>",
                unsafe_allow_html=True)
    st.caption("Dépose un CSV/Excel hétérogène. L'app normalise, enrichit (vraies sources), "
               "te montre un APERÇU, puis crée les fiches HubSpot après ta validation. "
               "Mode **dry-run par défaut** : rien n'est écrit tant que tu ne confirmes pas.")

    up = st.file_uploader("Fichier de leads (CSV ou Excel)", type=["csv", "xlsx", "xls"])
    if up is not None:
        try:
            raw = lo.read_file(up)
            mapped, mapping_report = lo.map_columns(raw)
            records = [lo.clean_record(r) for r in mapped.to_dict("records")]
            for rec in records:
                rec["route"] = lo.route(rec)
                rec["completeness"] = lo.completeness(rec)
        except Exception as e:
            st.error(f"Lecture impossible : {e}")
            st.stop()

        st.caption("Mapping colonnes : " + ", ".join(
            f"`{k}`→{v}" if v else f"`{k}`→(ignorée)" for k, v in mapping_report.items()))

        if st.button("🔎 Enrichir les leads (vraies sources)"):
            key = os.getenv("GOOGLE_PLACES_API_KEY")
            with st.spinner("Enrichissement (BAN, SIRENE, Places, site)…"):
                records = [enrich_lead(r, places_key=key) for r in records]
            st.session_state["import_records"] = records

        records = st.session_state.get("import_records", records)
        df_prev = pd.DataFrame(records)
        df_prev["créer"] = df_prev["route"] != "a_verifier"
        cols = ["créer", "company", "domain", "email", "phone", "sport_category",
                "number_of_courts", "current_booking_system", "city", "route", "completeness"]
        cols = [c for c in cols if c in df_prev.columns]
        edited = st.data_editor(df_prev[cols], hide_index=True, width="stretch",
                                disabled=[c for c in cols if c != "créer"])

        c1, c2 = st.columns([1, 2])
        with c1:
            dry = st.toggle("Dry-run (simulation)", value=True,
                            help="ON = aucune écriture ; OFF = création réelle dans HubSpot")
        with c2:
            confirm = False
            if not dry:
                confirm = st.checkbox("✅ Je confirme l'écriture RÉELLE dans HubSpot")

        if st.button("🚀 Valider la sélection", type="primary", disabled=(not dry and not confirm)):
            selected = [records[i] for i in edited.index[edited["créer"]]]
            reports = [create_lead(r, dry_run=dry) for r in selected]
            ok = sum(1 for r in reports if r.get("created") or r.get("would_create", {}).get("company"))
            dup = sum(1 for r in reports if r.get("duplicate"))
            mode = "SIMULATION (rien écrit)" if dry else "ÉCRITURE RÉELLE"
            st.success(f"[{mode}] {len(selected)} leads traités · {ok} à créer/créés · {dup} doublons ignorés.")
            st.dataframe(pd.DataFrame([{
                "club": r["company"], "tier": r["tier"], "doublon": r["duplicate"],
                "company": (r.get("created", {}).get("company") or r.get("would_create", {}).get("company")),
                "deal": (r.get("created", {}).get("deal") or r.get("would_create", {}).get("deal")),
                "contact": (r.get("created", {}).get("contact") or r.get("would_create", {}).get("contact")),
                "erreurs": "; ".join(r.get("errors", [])),
            } for r in reports]), hide_index=True, width="stretch")
```

- [ ] **Step 4 : Smoke AppTest**

Run:
```bash
python3 -c "
import warnings; warnings.filterwarnings('ignore')
from streamlit.testing.v1 import AppTest
at = AppTest.from_file('app.py', default_timeout=300); at.run()
print('exc=%d err=%d -> %s' % (len(at.exception), len(at.error), 'OK' if not at.exception and not at.error else 'ECHEC'))
for e in at.exception: print(e)
"
```
Expected: `exc=0 err=0 -> OK` (l'onglet se charge ; sans upload il ne déclenche aucun appel).

- [ ] **Step 5 : Checkpoint** — relancer toutes les suites + AppTest.

---

## Task 6 : Mise à jour CLAUDE.md & `.env.example`

**Files:**
- Modify: `CLAUDE.md`
- Modify: `.env.example`

- [ ] **Step 1 : `.env.example`** — ajouter :

```
# Enrichissement (optionnel) : si absent, l'étape Google Places est ignorée (dégradé propre).
GOOGLE_PLACES_API_KEY=
# HubSpot : pour l'import de leads, le token doit avoir les scopes WRITE
# crm.objects.companies.write / crm.objects.contacts.write / crm.objects.deals.write
```

- [ ] **Step 2 : `CLAUDE.md`** — dans « Hors-scope assumé », remplacer la puce « Création / import de clubs dans HubSpot » par :

```markdown
- **Import de leads → création HubSpot : désormais IN-SCOPE**, derrière l'onglet « Import leads » :
  fichier → normalisation → enrichissement (BAN/SIRENE/Places, agents IA validés) → **aperçu** →
  bouton **Valider** (dry-run par défaut). L'écriture passe par la **frontière unique `hubspot_write.py`**
  (CLAUDE.md #3) et UNIQUEMENT après action humaine explicite (CLAUDE.md #1 préservé). Dédup = signaler & ignorer.
```

- [ ] **Step 3 : Checkpoint final** — toutes les suites + AppTest verts :

```bash
for t in test_sourcing test_pipeline test_copilote test_geo test_leads_onboarding test_leads_agents test_leads_enrich test_hubspot_write; do
  python3 tests/$t.py >/dev/null 2>&1 && echo "$t OK" || echo "$t FAIL"; done
```
Expected: tout OK.

- [ ] **Step 4 : 1ʳᵉ écriture réelle contrôlée** — sur UN lead test, dry-run OFF + confirmation, vérifier la création dans HubSpot + read-back, puis archiver la fiche test. Confirme que les associations company↔contact↔deal fonctionnent (sinon basculer en v4 comme noté en Task 4).

---

## Self-Review (effectuée)

**Couverture spec** : §4 modules → Tasks 1-4 ; §7 agents → Task 2 ; §8 enrichissement/provenance → Task 3 ; §6 schéma/mapping → Tasks 1+4 ; §9 aperçu + §10 garde-fous → Tasks 4-5 ; §12 tests → chaque task ; §13 CLAUDE.md/.env → Task 6. ✔
**Placeholders** : aucun TBD/TODO ; code complet à chaque step. ✔
**Cohérence des types** : `clean_record`/`enrich_lead`/`build_payloads`/`create_lead` partagent le dict `rec` aux mêmes clés (`TARGET_FIELDS` + `_sources` + `route`/`completeness`) ; `dealstage="appointmentscheduled"`, `hs_priority="high"` cohérents spec↔code. ✔
**Risque connu** : libellés d'associations v3 vs v4 → vérif Task 6 Step 4 (1 lead test).

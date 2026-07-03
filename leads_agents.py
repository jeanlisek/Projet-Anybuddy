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
    """Appel Mistral JSON contraint. Renvoie le dict parsé ou None (pas de clé / erreur)."""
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
    """Ne garde que les champs du schéma cible ; tout le reste -> None.
    Robuste aux formes que le LLM renvoie parfois (Lusser : la validation ne crashe jamais) :
    réponse emballée {"mapping": {...}}, valeur imbriquée {"col": {"field": "x"}}, ou non-str."""
    allowed = set(TARGET_FIELDS) | {"_contact_name"}
    if not isinstance(parsed, dict):
        return {}
    # Emballage courant : {"mapping": {...}} / {"columns": {...}} -> on déballe
    if len(parsed) == 1:
        (only_v,) = parsed.values()
        if isinstance(only_v, dict) and not (only_v.keys() & {"field", "champ", "value", "target"}):
            parsed = only_v
    out = {}
    for k, v in parsed.items():
        if isinstance(v, dict):                      # imbrication {"col": {"field": "x"}} -> "x"
            v = v.get("field") or v.get("champ") or v.get("value") or v.get("target")
        out[str(k)] = v if (isinstance(v, str) and v in allowed) else None
    return out


# Glossaire d'1 ligne par champ cible : aide le LLM à mapper le BON champ (sinon il devine sur le seul nom).
_FIELD_GLOSSARY = (
    "company = nom du club / de l'établissement ; "
    "domain = domaine web seul (ex: club.fr) ; website = URL complète du site ; "
    "phone = numéro de téléphone ; email = adresse email de contact ; "
    "sport_category = sport(s) pratiqué(s) (tennis, padel, badminton, squash, basket, beach volley, foot 5) ; "
    "number_of_courts = nombre de terrains / courts / pistes ; "
    "current_booking_system = logiciel ou plateforme de réservation ; "
    "city = ville / commune ; address = adresse postale (rue) ; zip = code postal ; "
    "firstname = prénom du contact ; lastname = nom du contact ; "
    "_contact_name = nom complet du gérant / responsable (prénom + nom à scinder)"
)


def agent_map_columns(headers, sample_rows):
    """Propose un mapping {en-tête: champ|null} pour les colonnes non résolues. Validé contre le schéma."""
    system = (
        "Tu mappes les en-têtes d'un fichier de prospects (clubs de sport) vers un schéma CRM. "
        "Pour CHAQUE en-tête fourni, choisis le champ cible le plus probable en t'appuyant sur le nom "
        "de l'en-tête ET sur les valeurs d'exemple (sample_rows) — ex. une colonne remplie d'emails -> email, "
        "de nombres -> number_of_courts. "
        "Réponds en JSON PLAT {\"<entete>\": \"<champ>\"|null}, une entrée par en-tête, sans imbrication. "
        "Champs autorisés UNIQUEMENT : " + ", ".join(TARGET_FIELDS) + ", _contact_name. "
        "Signification des champs — " + _FIELD_GLOSSARY + ". "
        "Chaque en-tête va vers AU PLUS un champ ; si aucun ne correspond, mets null. "
        "N'invente aucun champ hors de cette liste. "
        'Exemple — entrée headers=["Nom du club","Tel","Discipline","Ref interne"], '
        'sample_rows=[{"Nom du club":"Padel Time","Tel":"0612...","Discipline":"padel","Ref interne":"X7"}] '
        '-> {"Nom du club":"company","Tel":"phone","Discipline":"sport_category","Ref interne":null}.'
    )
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


def _email_in_text(text, domain):
    """Premier email du texte (préfère le domaine du club s'il y est)."""
    found = re.findall(r"[^@\s]+@[^@\s]+\.[^@\s]+", text or "")
    for e in found:
        if domain and e.lower().endswith("@" + domain.lower()):
            return e.lower()
    return found[0].lower() if found else ""


def _validate_contact(proposed, source_text):
    """Anti-hallucination : on ne garde un email/tél QUE s'il figure dans le texte source."""
    p = proposed or {}
    src = (source_text or "")
    src_low = src.lower()
    src_digits = re.sub(r"\D", "", src)

    email = str(p.get("email") or "").strip().lower()
    if not (EMAIL_RE.match(email) and email in src_low):
        email = ""

    phone_digits = re.sub(r"\D", "", str(p.get("phone") or ""))
    phone = _normalize_phone(phone_digits) if (phone_digits and phone_digits in src_digits) else ""

    return {"firstname": str(p.get("firstname") or "").strip(),
            "lastname": str(p.get("lastname") or "").strip(),
            "email": email, "phone": phone}


def agent_extract_contact(text, club_name, domain):
    """Extrait {firstname,lastname,email,phone} d'un TEXTE réel. Email/tél gardés seulement s'ils y figurent."""
    if not text or not text.strip():
        return {"firstname": "", "lastname": "", "email": "", "phone": ""}
    system = ("Extrait les coordonnées du gérant/contact d'un club depuis le TEXTE fourni. "
              'Réponds en JSON {"firstname","lastname","email","phone"}. '
              "Préfère une PERSONNE nommée (gérant, directeur, responsable) à une boîte générique "
              "(contact@, info@) : mets alors firstname/lastname de cette personne. "
              "RÈGLE ABSOLUE : n'extrais QUE ce qui est présent littéralement dans le texte. "
              "Si une info est absente, mets une chaîne vide. N'invente JAMAIS d'email ni de téléphone.")
    user = json.dumps({"club": club_name, "domain": domain, "text": text[:6000]}, ensure_ascii=False)
    parsed = _ask_mistral(system, user)
    if parsed is None:                       # repli déterministe : regex sur le texte réel
        ph = _PHONE_RE.search(text)
        parsed = {"email": _email_in_text(text, domain), "phone": ph.group(0) if ph else ""}
    return _validate_contact(parsed, text)


# --- Agent #3 : justification du deal ------------------------------------
def _rationale_fallback(b):
    need = ("aucune réservation en ligne (besoin de remplissage maximal)"
            if str(b.get("booking", "")).lower().startswith("aucun")
            else f"logiciel actuel : {b.get('booking') or 'inconnu'}")
    zone = f" {b['zone']}." if b.get("zone") else ""
    return (f"{b.get('courts', '?')} terrains, {need}, sport {b.get('sport', '?')} "
            f"→ score {b.get('score', '?')} = {b.get('tier', '?')}.{zone} "
            f"Fort potentiel de créneaux à remplir, à qualifier en priorité.")[:300]


def agent_deal_rationale(breakdown):
    """Justification stratégique (1-2 phrases), basée UNIQUEMENT sur les données fournies
    (score de remplissage + contexte zone blanche / couverture de la commune)."""
    system = ("Rédige en 1 à 2 phrases la justification stratégique du potentiel d'un club pour Anybuddy "
              "(dont le North Star est le REMPLISSAGE des créneaux). Appuie-toi UNIQUEMENT sur les données "
              "fournies : terrains, logiciel de résa, sport, score, ET le contexte de couverture "
              "(zone blanche = marché présent mais peu/pas de clubs Anybuddy = cible d'acquisition prioritaire). "
              'Réponds en JSON {"rationale": "..."}. N\'ajoute aucun chiffre absent des données.')
    parsed = _ask_mistral(system, json.dumps(breakdown, ensure_ascii=False))
    if parsed and str(parsed.get("rationale") or "").strip():
        return str(parsed["rationale"]).strip()[:400]
    return _rationale_fallback(breakdown)

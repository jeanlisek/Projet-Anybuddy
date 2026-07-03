"""
copilote.py — Copilote langage naturel (LECTURE SEULE).

Forme Lusser : Mistral **propose** une intention -> Python **valide** le schéma -> l'app applique des **filtres**.
L'IA ne sert qu'au LANGAGE (comprendre « padel sans résa en ligne près de Lyon »), JAMAIS à aller
chercher la donnée ni à écrire. Sans MISTRAL_API_KEY : repli déterministe par mots-clés (ça marche quand même).

Sortie validée : {sports: [..], dep: '69'|None, lieu: 'Lyon'|None, sans_resa_en_ligne: bool, used_llm: bool}.
"""
import json
import os
import re

import requests
from dotenv import load_dotenv

from anybuddy_sourcing import SPORT_NAMES, slug, insee_to_dep  # insee_to_dep ré-exporté (util géo partagé)

MISTRAL_URL = "https://api.mistral.ai/v1/chat/completions"
MISTRAL_MODEL = "mistral-small-latest"
BAN_URL = "https://api-adresse.data.gouv.fr/search/"

# synonymes -> sport Anybuddy (pour le repli déterministe)
SPORT_SYNONYMS = {
    "Tennis": ["tennis"],
    "Padel": ["padel"],
    "Badminton": ["badminton", "bad"],
    "Squash": ["squash"],
    "Basket": ["basket", "basketball"],
    "Beach volley": ["beach", "volley", "beachvolley"],
    "Foot 5": ["foot", "foot5", "futsal", "football", "five"],
}
NO_BOOKING_HINTS = ["sans resa", "sans reservation", "pas de resa", "pas de reservation",
                    "sans reservation en ligne", "papier", "excel", "aucun"]


def _load_key():
    load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
    return os.getenv("MISTRAL_API_KEY")


# --------------------------------------------------------------------------
# 1. Mistral (propose) — uniquement le langage, sortie JSON contrainte
# --------------------------------------------------------------------------
def _ask_mistral(question, key):
    system = (
        "Tu convertis une question en FILTRES pour un cockpit d'acquisition de clubs de sport (marché français). "
        "Réponds UNIQUEMENT en JSON valide, sans texte autour : "
        '{"sports": [], "dep": null, "lieu": null, "sans_resa_en_ligne": false}.\n'
        "- sports = sous-ensemble EXACT de : Tennis, Padel, Badminton, Squash, Basket, Beach volley, Foot 5 "
        "(sinon []).\n"
        '- dep = numéro du département français concerné, en texte : "69", "75", "33", "2A", "974". '
        'Déduis-le d\'une VILLE connue citée (Lyon -> "69", Paris -> "75", Bordeaux -> "33"), sinon null.\n'
        "- lieu = nom de la ville/commune citée telle quelle, sinon null.\n"
        "- sans_resa_en_ligne = true si l'utilisateur veut des clubs SANS réservation en ligne "
        "(papier/Excel, « sans résa »).\n"
        "N'invente jamais une ville ou un département absent de la question (déduire le dép d'une ville "
        "connue est autorisé ; inventer une ville ne l'est pas).\n"
        "Exemples :\n"
        '  « padel sans résa près de Lyon » -> {"sports":["Padel"],"dep":"69","lieu":"Lyon","sans_resa_en_ligne":true}\n'
        '  « tennis et squash dans le 33 » -> {"sports":["Tennis","Squash"],"dep":"33","lieu":null,"sans_resa_en_ligne":false}\n'
        '  « montre les zones blanches » -> {"sports":[],"dep":null,"lieu":null,"sans_resa_en_ligne":false}'
    )
    body = {
        "model": MISTRAL_MODEL,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": question}],
        "response_format": {"type": "json_object"},
        "temperature": 0,
    }
    r = requests.post(MISTRAL_URL, headers={"Authorization": f"Bearer {key}"},
                      json=body, timeout=30)
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])


# --------------------------------------------------------------------------
# 2. Repli déterministe (sans clé) — mots-clés
# --------------------------------------------------------------------------
def _keyword_fallback(question):
    q = " " + slug(question).replace("-", " ") + " "
    sports = [s for s, syns in SPORT_SYNONYMS.items()
              if any(f" {syn} " in q for syn in syns)]
    sans_resa = any(h in q for h in NO_BOOKING_HINTS)
    # frontières de mot \b -> évite que « a » matche dans « resA en ligne »
    m = re.search(r"\b(?:pres de|autour de|proche de|vers|a|sur|dans)\s+([a-z]+(?:\s[a-z]+)?)", q)
    lieu = m.group(1).strip() if m else None
    if lieu and lieu in {"le", "la", "les", "l", "du", "de", "des", "en", "au", "aux"}:
        lieu = None                                  # mot-outil capturé -> pas un lieu
    return {"sports": sports, "lieu": lieu, "sans_resa_en_ligne": sans_resa}


# --------------------------------------------------------------------------
# 3. Validation Python (Lusser) — on ne fait JAMAIS confiance aveugle au LLM
# --------------------------------------------------------------------------
def _valid_dep(d):
    """Valide un n° de département proposé par le LLM -> format RES, ou None si invalide (jamais confiance aveugle)."""
    d = _norm_dep(d) if d not in (None, "") else None
    if not d:
        return None
    if d in ("2A", "2B"):
        return d
    if re.fullmatch(r"97[1-6]|98[4-9]", d):        # DOM-TOM
        return d
    if d.isdigit() and 1 <= int(d) <= 95 and int(d) != 20:   # métropole (20 = Corse -> 2A/2B)
        return str(int(d))
    return None


def _validate(parsed):
    sports = [s for s in (parsed.get("sports") or []) if s in SPORT_NAMES]
    lieu = parsed.get("lieu") or None
    return {"sports": sports, "dep": _valid_dep(parsed.get("dep")), "lieu": lieu,
            "sans_resa_en_ligne": bool(parsed.get("sans_resa_en_ligne"))}


def resolve_place_to_dep(lieu):
    """Ville -> département (format RES) via BAN + INSEE. Lecture seule, jamais inventé."""
    if not lieu:
        return None, None
    try:
        r = requests.get(BAN_URL, params={"q": lieu, "type": "municipality", "limit": 1}, timeout=15)
        feats = r.json().get("features", [])
        if feats:
            p = feats[0].get("properties", {})
            return insee_to_dep(p.get("citycode"), p.get("postcode")), (p.get("city") or lieu)
    except (requests.RequestException, KeyError, ValueError):
        pass
    return None, lieu


def interpret(question):
    """NL -> intention validée. Utilise Mistral si clé présente, sinon repli mots-clés."""
    if not question or not question.strip():
        return {"sports": [], "dep": None, "lieu": None,
                "sans_resa_en_ligne": False, "used_llm": False}
    key = _load_key()
    parsed, used_llm = None, False
    if key:
        try:
            parsed, used_llm = _ask_mistral(question, key), True
        except Exception:
            parsed = None
    if parsed is None:
        parsed = _keyword_fallback(question)
    v = _validate(parsed)
    # Priorité dép : (1) n° EXPLICITE tapé (contexte requis, évite « 8 terrains ») >
    # (2) dép proposé par le LLM (déduit de la ville, déjà validé) > (3) résolution BAN de la ville (fallback).
    mdep = re.search(r"\b(?:dans le|le|dep\.?|dpt|d[ée]partement)\s+(2[ab]|97\d|[1-9]\d?)\b",
                     question.lower())
    if mdep:
        dep, lieu_label = _norm_dep(mdep.group(1)), (v["lieu"] or f"dép. {mdep.group(1)}")
    elif v["dep"]:
        dep, lieu_label = v["dep"], (v["lieu"] or f"dép. {v['dep']}")
    else:
        dep, lieu_label = resolve_place_to_dep(v["lieu"])
    return {"sports": v["sports"], "dep": dep, "lieu": lieu_label,
            "sans_resa_en_ligne": v["sans_resa_en_ligne"], "used_llm": used_llm}


def _norm_dep(s):
    """Normalise un n° de dép saisi vers le format RES ('1'..'9' sans zéro, '2A'/'2B', '97x')."""
    s = str(s).strip().lower()
    if s in ("2a", "2b"):
        return s.upper()
    if len(s) == 3 and s[:2] in ("97", "98"):
        return s
    return str(int(s)) if s.isdigit() else s

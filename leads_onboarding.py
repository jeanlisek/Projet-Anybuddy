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

from anybuddy_sourcing import slug, ANYBUDDY_SPORTS  # noqa: F401 (ANYBUDDY_SPORTS = périmètre 7 sports)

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

# Synonymes sport -> sport Anybuddy (en slug sans tirets).
_SPORT_SYN = {
    "tennis": "Tennis", "padel": "Padel", "badminton": "Badminton", "bad": "Badminton",
    "squash": "Squash", "basket": "Basket", "basketball": "Basket",
    "beach": "Beach volley", "volley": "Beach volley", "beachvolley": "Beach volley",
    "foot": "Foot 5", "foot5": "Foot 5", "futsal": "Foot 5", "football": "Foot 5", "five": "Foot 5",
}

# Valeurs autorisées current_booking_system = picklist RÉELLE du portail HubSpot (vérifiée via get_properties) :
# Ten'Up (FFT) · BalleJaune · Gestion Sports · Anybuddy natif · Aucun (papier/Excel) · Autre.
_BOOKING_SYN = {
    "aucun": "Aucun (papier/Excel)", "papier": "Aucun (papier/Excel)", "excel": "Aucun (papier/Excel)",
    "tenup": "Ten'Up (FFT)", "ten up": "Ten'Up (FFT)", "fft": "Ten'Up (FFT)",
    "ballejaune": "BalleJaune", "balle jaune": "BalleJaune",
    "gestion sports": "Gestion Sports", "gestionsports": "Gestion Sports",
    "anybuddy": "Anybuddy natif", "anybuddy natif": "Anybuddy natif",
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
    first = text.splitlines()[0] if text.splitlines() else ""
    sep = ";" if first.count(";") >= first.count(",") else ","
    return pd.read_csv(io.StringIO(text), sep=sep, dtype=str).fillna("")


def _match_field(header):
    """Rattache un en-tête à un champ cible : match EXACT d'abord, sinon match par TOKEN
    (« Logiciel de résa » -> current_booking_system). Ambigu (>=2 champs) -> None (agent #1 / humain)."""
    hs = slug(header)
    exact = _SYN_BY_SLUG.get(hs)
    if exact:
        return exact
    tokens = set(hs.split("-"))
    matches = set()
    for field, syns in SYNONYMS.items():
        for s in syns:
            ss = slug(s)
            if (("-" in ss and ss in hs) or ss in tokens):   # multi-mots en substring, sinon token entier
                matches.add(field)
                break
    return matches.pop() if len(matches) == 1 else None


def map_columns(df):
    """Recolonne le DataFrame au schéma cible via la table de synonymes.
    Retourne (df_mappé, rapport {col_origine: champ|None}). Colonnes non résolues -> None (agent #1)."""
    report = {}
    rename = {}
    for col in df.columns:
        field = _match_field(col)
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

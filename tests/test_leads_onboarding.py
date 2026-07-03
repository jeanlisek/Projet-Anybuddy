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


def test_map_columns_token_match_multiword_header():
    # En-tête multi-mots : « Logiciel de résa » doit être rattaché via un token, pas ignoré.
    df = pd.DataFrame(columns=["Logiciel de résa", "Adresse complète"])
    _, report = map_columns(df)
    assert report["Logiciel de résa"] == "current_booking_system"
    assert report["Adresse complète"] == "address"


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


def test_clean_booking_normalized_to_hubspot_picklist():
    # picklist réelle : Ten'Up (FFT) · BalleJaune · Gestion Sports · Anybuddy natif · Aucun · Autre
    assert clean_record({"current_booking_system": "gestion sports"})["current_booking_system"] == "Gestion Sports"
    assert clean_record({"current_booking_system": "Anybuddy"})["current_booking_system"] == "Anybuddy natif"
    assert clean_record({"current_booking_system": "papier"})["current_booking_system"] == "Aucun (papier/Excel)"
    assert clean_record({"current_booking_system": "Doinsport"})["current_booking_system"] == "Autre"  # inconnu -> Autre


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

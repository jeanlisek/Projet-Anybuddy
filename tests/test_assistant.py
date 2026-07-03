"""Tests offline de assistant.py (parsing #terrains, cibles, filtre) — interpret mocké (sans réseau)."""
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import assistant as A  # noqa: E402


def test_min_courts_parsing():
    assert A._min_courts("cibles padel +8 terrains dans le 33") == 8
    assert A._min_courts("clubs avec au moins 12 terrains") == 12
    assert A._min_courts("10 terrains minimum") == 10
    assert A._min_courts("zones blanches padel") == 0


def test_dep_override_explicit_number_wins():
    assert A._dep_override("zone blanche 49") == "49"           # « 49 » nu -> dép 49 (bug corrigé)
    assert A._dep_override("cibles padel +8 terrains dans le 33") == "33"   # pas confondu avec 8 terrains
    assert A._dep_override("top 5 cibles dans le 75") == "75"
    assert A._dep_override("clubs en corse 2a") == "2A"
    assert A._dep_override("couverture tennis a Lyon") is None  # aucun n° -> on laisse le lieu au copilote


def _fixtures():
    res = pd.DataFrame([
        {"res_key": "A", "inst_nom": "Padel Alpha", "dep_code": "33", "commune": "Bordeaux",
         "courts": 10, "sports": ["Padel"]},
        {"res_key": "B", "inst_nom": "Padel Beta", "dep_code": "33", "commune": "Lacanau",
         "courts": 6, "sports": ["Padel"]},
    ])
    clubs = pd.DataFrame({"scope": [], "dep": [], "commune": [], "geo_status": [],
                          "geo_source": [], "matched_res_key": []})
    return res, clubs


def test_compute_facts_targets_and_min_filter():
    res, clubs = _fixtures()
    orig = A.interpret
    try:
        A.interpret = lambda q: {"dep": "33", "sports": ["Padel"], "lieu": None,
                                 "sans_resa_en_ligne": False, "used_llm": False}
        facts, targets, _ = A.compute_facts("cibles padel dans le 33", res, clubs)
        assert facts["zones_blanches"] >= 1                     # Bordeaux (10 terrains) = zone blanche
        assert any(t["nom"] == "Padel Alpha" for t in targets)
        assert all("maps" in t for t in targets)               # #2 lien Maps présent
        # #3 filtre « +12 terrains » -> Alpha (10) exclu -> aucune cible
        _f2, targets2, _ = A.compute_facts("cibles padel +12 terrains dans le 33", res, clubs)
        assert targets2 == []
    finally:
        A.interpret = orig


def test_targets_to_leads_maps_to_crm_schema():
    targets = [{"nom": "Padel Alpha", "commune": "Bordeaux", "dep": "33", "terrains": 10,
                "phone": "0612345678", "email": "CONTACT@Alpha.FR"}]
    # sport unique dans la requête -> reporté sur le lead ; nettoyage déterministe (tél +33, email lowercase)
    recs = A.targets_to_leads(targets, sports=["Padel"])
    r = recs[0]
    assert r["company"] == "Padel Alpha"
    assert r["city"] == "Bordeaux"
    assert r["number_of_courts"] == "10"
    assert r["sport_category"] == "Padel"
    assert r["dep"] == "33"
    assert r["phone"] == "+33612345678"
    assert r["email"] == "contact@alpha.fr"
    # plusieurs sports (ou "tous les sports") -> pas de sport imposé (à compléter), jamais inventé
    assert A.targets_to_leads(targets, sports=["Padel", "Tennis"])[0]["sport_category"] == ""
    assert A.targets_to_leads(targets, sports="tous les sports")[0]["sport_category"] == ""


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

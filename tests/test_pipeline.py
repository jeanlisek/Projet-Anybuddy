"""
Tests offline du cœur du pipeline (sans réseau) : scoring remplissage, matching, zones blanches.
Lance : python3 tests/test_pipeline.py
Verrouille notamment B1 (pas de fuite inter-départements) et B2 (arrondissements crédités).
"""
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from anybuddy_sourcing import aggregate_installations  # noqa: E402
from pipeline import (  # noqa: E402
    fill_score, match_club, build_inverted_index, compute_white_zones, commune_market_context,
)


def test_commune_market_context_white_zone():
    res = pd.DataFrame([
        {"res_key": "a", "dep_code": "33", "commune": "Bordeaux", "courts": 10},
        {"res_key": "b", "dep_code": "33", "commune": "Bordeaux", "courts": 5},
    ])
    no_clubs = pd.DataFrame({"dep": [], "commune": [], "geo_status": []})
    ctx = commune_market_context("33", "Bordeaux", res, no_clubs)
    assert ctx["res_courts"] == 15 and ctx["res_installations"] == 2
    assert ctx["anybuddy"] == 0 and ctx["white_zone"] is True
    # un club Anybuddy présent dans la commune -> plus une zone blanche
    clubs = pd.DataFrame([{"dep": "33", "commune": "Bordeaux", "geo_status": "plotted"}])
    ctx2 = commune_market_context("33", "Bordeaux", res, clubs)
    assert ctx2["anybuddy"] == 1 and ctx2["white_zone"] is False


# --- fill_score (remplace le hack GPS=Hot) ---
def test_fill_score_hot_padel_sans_resa():
    score, tier = fill_score(8, "Aucun (papier/Excel)", {"Padel"})
    assert (score, tier) == (8 * 4 + 30 + 8, "Hot")     # 70

def test_fill_score_cold_equipe():
    score, tier = fill_score(0, "Ten'Up (FFT)", {"Tennis"})
    assert (score, tier) == (4, "Cold")

def test_fill_score_warm():
    score, tier = fill_score(5, "Autre", {"Tennis"})
    assert (score, tier) == (5 * 4 + 12, "Warm")        # 32


# --- match_club ---
def _lyon_index():
    res = aggregate_installations([
        {"inst_numero": "I1", "inst_nom": "Tennis Club de Lyon", "inst_cp": "69001",
         "new_name": "Lyon", "dep_code": "69", "reg_nom": "ARA",
         "aps_name": ["Tennis"], "equip_coordonnees": {"lon": 4.83, "lat": 45.76}},
    ])
    inv, _ = build_inverted_index(res)
    return res, inv

def test_match_review_when_no_geo_corroboration():
    res, inv = _lyon_index()
    club = pd.Series({"name": "Tennis Club de Lyon", "sport_category": "Tennis", "zip": "", "city": ""})
    assert match_club(club, res, inv)["decision"] == "review"   # nom fort mais pas de géo -> revue

def test_match_reject_on_sport_conflict():
    res, inv = _lyon_index()
    club = pd.Series({"name": "Tennis Club de Lyon", "sport_category": "Squash", "zip": "", "city": ""})
    assert match_club(club, res, inv)["decision"] == "reject"   # installation Tennis vs club Squash


# --- compute_white_zones : B1 (inter-dép) + B2 (arrondissements) ---
def _res_paris_lyon():
    return pd.DataFrame([
        {"res_key": "A", "commune": "Paris 13e Arrondissement", "dep_code": "75", "courts": 10},
        {"res_key": "B", "commune": "Lyon 3e Arrondissement", "dep_code": "69", "courts": 12},
    ])

def test_white_zones_arrondissement_credited():
    # un club « Paris » (dép 75) crédite « Paris 13e Arrondissement » (B2)
    clubs = pd.DataFrame([{"geo_status": "approx_commune", "dep": "75", "commune": "Paris"}])
    wz = compute_white_zones(_res_paris_lyon(), clubs)
    paris = wz[wz["commune"] == "Paris 13e Arrondissement"].iloc[0]
    lyon = wz[wz["commune"] == "Lyon 3e Arrondissement"].iloc[0]
    assert paris["anybuddy"] == 1 and not paris["white_zone"]    # crédité
    assert lyon["anybuddy"] == 0 and lyon["white_zone"]          # Lyon reste zone blanche

def test_white_zones_no_cross_department_leak():
    # un club « Lyon » mais en dép 33 ne doit PAS créditer Lyon (69) (B1)
    clubs = pd.DataFrame([{"geo_status": "approx_commune", "dep": "33", "commune": "Lyon"}])
    wz = compute_white_zones(_res_paris_lyon(), clubs)
    lyon69 = wz[wz["commune"] == "Lyon 3e Arrondissement"].iloc[0]
    assert lyon69["anybuddy"] == 0                               # pas de fuite inter-département


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {t.__name__} -> {e!r}")
        except Exception as e:
            failed += 1
            print(f"  ERROR {t.__name__} -> {e!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} tests OK")
    sys.exit(1 if failed else 0)

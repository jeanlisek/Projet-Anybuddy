"""
Test ciblé de geo.py — sans réseau (H3 + agrégations sont 100 % locales).
Lance : python3 tests/test_geo.py
Ne teste PAS assign_departement / reverse_commune / load_departements (réseau) — couverts en smoke réel.
"""
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from geo import (norm_dep, h3_white_zones, h3_geojson, coverage_by_departement)  # noqa: E402


def test_norm_dep_res_format():
    assert norm_dep("01") == "1"
    assert norm_dep("69") == "69"
    assert norm_dep("2A") == "2A"
    assert norm_dep("971") == "971"
    assert norm_dep("") is None


def test_h3_white_zone_dense_without_anybuddy():
    # Lyon : 12 terrains RES, AUCUN club Anybuddy -> zone blanche.
    res = pd.DataFrame({"res_key": ["L1"], "lat": [45.76], "lon": [4.83], "courts": [12]})
    clubs = pd.DataFrame({"lat": [], "lon": [], "geo_status": []})
    cells = h3_white_zones(res, clubs, resolution=6, min_courts=8)
    assert len(cells) == 1
    assert bool(cells.iloc[0]["white_zone"]) is True
    assert cells.iloc[0]["anybuddy"] == 0


def test_h3_not_white_when_anybuddy_present():
    # Même cellule, un club Anybuddy présent -> plus une zone blanche, couverture > 0.
    res = pd.DataFrame({"res_key": ["P1"], "lat": [48.8550], "lon": [2.3500], "courts": [10]})
    clubs = pd.DataFrame({"lat": [48.8551], "lon": [2.3501], "geo_status": ["plotted"]})
    cells = h3_white_zones(res, clubs, resolution=6, min_courts=8)
    row = cells.iloc[0]
    assert bool(row["white_zone"]) is False
    assert row["anybuddy"] == 1
    assert row["coverage_pct"] > 0


def test_h3_ignores_missing_coords():
    res = pd.DataFrame({"res_key": ["X"], "lat": [None], "lon": [None], "courts": [5]})
    clubs = pd.DataFrame({"lat": [], "lon": [], "geo_status": []})
    assert len(h3_white_zones(res, clubs)) == 0


def test_h3_geojson_shape():
    res = pd.DataFrame({"res_key": ["a", "b"], "lat": [48.85, 45.76],
                        "lon": [2.35, 4.83], "courts": [10, 12]})
    clubs = pd.DataFrame({"lat": [], "lon": [], "geo_status": []})
    cells = h3_white_zones(res, clubs)
    gj = h3_geojson(cells)
    assert gj["type"] == "FeatureCollection"
    assert len(gj["features"]) == len(cells)
    f = gj["features"][0]
    assert f["geometry"]["type"] == "Polygon"
    # un anneau fermé : premier point == dernier point
    ring = f["geometry"]["coordinates"][0]
    assert ring[0] == ring[-1]
    assert f["id"] == cells.iloc[0]["h3"]


def test_coverage_by_departement_aggregates():
    # 2 communes du 69 : une couverte, une non -> couverture 50 %, 1 zone blanche.
    wz = pd.DataFrame({
        "dep_code": ["69", "69"],
        "commune": ["Lyon", "Villeurbanne"],
        "res_installations": [10, 3],
        "res_courts": [40, 12],
        "anybuddy": [1, 0],
        "coverage_pct": [10.0, 0.0],
        "white_zone": [False, True],
    })
    cov = coverage_by_departement(wz)
    assert len(cov) == 1
    row = cov.iloc[0]
    assert row["dep"] == "69"
    assert row["coverage_pct"] == 50.0
    assert row["n_white"] == 1


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {t.__name__}  -> {e!r}")
        except Exception as e:
            failed += 1
            print(f"  ERROR {t.__name__}  -> {e!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} tests OK")
    sys.exit(1 if failed else 0)

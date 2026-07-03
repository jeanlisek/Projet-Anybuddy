"""
Test ciblé de anybuddy_sourcing.py — sans réseau (fixtures en dur).
Lance : python3 tests/test_sourcing.py
Couvre les 2 points de correctness critiques : parsing des coordonnées (anti-swap)
et agrégation équipements -> installations (comptage terrains, sport_category).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from anybuddy_sourcing import parse_coord, aggregate_installations, slug  # noqa: E402


def test_parse_coord_dict_normal():
    # equip_coordonnees RES = {'lon','lat'} -> (lat, lon)
    assert parse_coord({"lon": 2.366652, "lat": 48.818154}) == (48.818154, 2.366652)


def test_parse_coord_rejects_out_of_france():
    # Un point hors BBox France -> rejeté (jamais inventé), pas plotté.
    assert parse_coord({"lon": -73.9, "lat": 40.7}) == (None, None)   # New York


def test_parse_coord_rejects_swapped():
    # Si lat/lon étaient inversés (lat=2.36, lon=48.8), le point tombe hors France -> rejeté.
    assert parse_coord({"lat": 2.366652, "lon": 48.818154}) == (None, None)


def test_parse_coord_handles_garbage():
    assert parse_coord(None) == (None, None)
    assert parse_coord([2.3, 48.8]) == (None, None)       # liste : forme inattendue -> rejet
    assert parse_coord({"lon": None, "lat": None}) == (None, None)


def test_aggregate_groups_by_installation_and_counts_courts():
    rows = [
        # 2 courts de tennis, même installation
        {"inst_numero": "I1", "inst_nom": "Tennis Club de X", "inst_cp": "75001",
         "new_name": "Paris", "dep_code": "75", "reg_nom": "IDF",
         "aps_name": ["Tennis"], "equip_coordonnees": {"lon": 2.35, "lat": 48.85}},
        {"inst_numero": "I1", "inst_nom": "Tennis Club de X", "inst_cp": "75001",
         "new_name": "Paris", "dep_code": "75", "reg_nom": "IDF",
         "aps_name": ["Tennis"], "equip_coordonnees": {"lon": 2.35, "lat": 48.85}},
        # 1 court padel, autre installation
        {"inst_numero": "I2", "inst_nom": "Padel Attitude", "inst_cp": "44000",
         "new_name": "Nantes", "dep_code": "44", "reg_nom": "PDL",
         "aps_name": ["Padel"], "equip_coordonnees": {"lon": -1.55, "lat": 47.21}},
    ]
    df = aggregate_installations(rows)
    assert len(df) == 2
    i1 = df[df["res_key"] == "I1"].iloc[0]
    assert i1["courts"] == 2
    assert i1["sport_category"] == "Tennis"
    assert i1["has_coord"] and i1["lat"] == 48.85


def test_aggregate_multi_sport_and_out_of_catalog_filtered():
    rows = [
        {"inst_numero": "I3", "inst_nom": "Complexe Multi", "inst_cp": "69000",
         "new_name": "Lyon", "dep_code": "69", "reg_nom": "ARA",
         "aps_name": ["Tennis", "Padel"], "equip_coordonnees": {"lon": 4.83, "lat": 45.76}},
        # Basket = sport Anybuddy -> désormais INCLUS (libellé RES exact)
        {"inst_numero": "I4", "inst_nom": "Gymnase Basket", "inst_cp": "69000",
         "new_name": "Lyon", "dep_code": "69", "reg_nom": "ARA",
         "aps_name": ["Basket-Ball"], "equip_coordonnees": {"lon": 4.83, "lat": 45.76}},
        # sport hors catalogue Anybuddy -> ignoré
        {"inst_numero": "I5", "inst_nom": "Mur d'escalade", "inst_cp": "69000",
         "new_name": "Lyon", "dep_code": "69", "reg_nom": "ARA",
         "aps_name": ["Escalade"], "equip_coordonnees": {"lon": 4.83, "lat": 45.76}},
    ]
    df = aggregate_installations(rows)
    assert len(df) == 2                                  # I3 + I4 ; l'escalade est exclue
    assert df[df["res_key"] == "I3"].iloc[0]["sport_category"] == "Multi-sport"
    assert df[df["res_key"] == "I4"].iloc[0]["sport_category"] == "Basket"


def test_slug():
    assert slug("Tennis Club de Saint-Étienne!") == "tennis-club-de-saint-etienne"


def test_offline_fallback_uses_stale_cache():
    """API RES injoignable + cache périmé -> on réutilise le cache (pas de crash), avec avertissement."""
    import json
    import tempfile
    import time
    import warnings
    import anybuddy_sourcing as src

    fd, cache = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    payload = [{"inst_numero": "ICACHE", "inst_nom": "Club Cache", "aps_name": ["Tennis"],
                "equip_coordonnees": {"lon": 2.35, "lat": 48.85}, "inst_cp": "75001",
                "new_name": "Paris", "dep_code": "75", "reg_nom": "IDF"}]
    with open(cache, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    stale = time.time() - (src.CACHE_TTL + 10)
    os.utime(cache, (stale, stale))                       # rend le cache périmé

    orig = (src.requests.get, src.time.sleep, src._cache_path)
    try:
        def boom(*a, **k):
            raise src.requests.exceptions.RequestException("offline")
        src.requests.get = boom
        src.time.sleep = lambda *a, **k: None            # pas d'attente réelle dans le test
        src._cache_path = lambda territory: cache
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            rows = src.fetch_res_equipments(territory={"dep": "75"})
        assert rows == payload                            # cache périmé réutilisé, aucun crash
        assert any("cache" in str(w.message).lower() for w in caught)  # averti
    finally:
        src.requests.get, src.time.sleep, src._cache_path = orig
        os.remove(cache)


def test_offline_no_cache_still_raises():
    """API injoignable ET aucun cache -> on lève (jamais de donnée inventée)."""
    import time
    import anybuddy_sourcing as src

    orig = (src.requests.get, src.time.sleep, src._cache_path)
    try:
        def boom(*a, **k):
            raise src.requests.exceptions.RequestException("offline")
        src.requests.get = boom
        src.time.sleep = lambda *a, **k: None
        src._cache_path = lambda territory: "/tmp/__res_cache_absent__.json"
        raised = False
        try:
            src.fetch_res_equipments(territory={"dep": "75"})
        except RuntimeError:
            raised = True
        assert raised
    finally:
        src.requests.get, src.time.sleep, src._cache_path = orig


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

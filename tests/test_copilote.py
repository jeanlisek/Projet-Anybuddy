"""
Test du repli déterministe du copilote (sans réseau ni clé Mistral).
Lance : python3 tests/test_copilote.py
Vérifie l'extraction sports / « sans résa » / lieu + la validation Lusser (sports hors catalogue ignorés).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from copilote import _keyword_fallback, _validate, insee_to_dep  # noqa: E402


def test_insee_to_dep_formats_res():
    assert insee_to_dep("69123") == "69"       # Lyon
    assert insee_to_dep("2A004") == "2A"       # Ajaccio (Corse)
    assert insee_to_dep("2B033") == "2B"       # Corse Haute
    assert insee_to_dep("01053") == "1"        # Bourg-en-Bresse (dép 1, sans zéro côté RES)
    assert insee_to_dep("97209") == "972"      # Fort-de-France (DOM)
    assert insee_to_dep("", "20000") == "20"   # fallback CP brut si pas d'INSEE
    assert insee_to_dep(None) is None


def test_fallback_padel_sans_resa_lyon():
    p = _keyword_fallback("padel sans résa en ligne près de Lyon")
    assert p["sports"] == ["Padel"]
    assert p["sans_resa_en_ligne"] is True
    assert p["lieu"] == "lyon"


def test_fallback_multi_sports():
    p = _keyword_fallback("tennis et badminton à Toulouse")
    assert set(p["sports"]) == {"Tennis", "Badminton"}
    assert p["lieu"] == "toulouse"
    assert p["sans_resa_en_ligne"] is False


def test_fallback_no_sport():
    p = _keyword_fallback("montre-moi les zones blanches")
    assert p["sports"] == []


def test_validate_drops_unknown_sport():
    v = _validate({"sports": ["Padel", "Pétanque", "Tennis"], "lieu": "Nice", "dep": "06",
                   "sans_resa_en_ligne": True})
    assert set(v["sports"]) == {"Padel", "Tennis"}     # Pétanque hors catalogue -> rejeté
    assert v["lieu"] == "Nice"
    assert v["dep"] == "6"                              # 06 -> format RES "6"
    assert v["sans_resa_en_ligne"] is True


def test_validate_dep_only_if_valid():
    assert _validate({"dep": "69"})["dep"] == "69"
    assert _validate({"dep": "2A"})["dep"] == "2A"
    assert _validate({"dep": "974"})["dep"] == "974"
    assert _validate({"dep": "999"})["dep"] is None    # inexistant -> rejeté (Lusser)
    assert _validate({"dep": "20"})["dep"] is None      # Corse = 2A/2B, pas "20"
    assert _validate({"dep": "paris"})["dep"] is None   # pas un n° -> rejeté


def test_validate_handles_garbage():
    v = _validate({})
    assert v == {"sports": [], "dep": None, "lieu": None, "sans_resa_en_ligne": False}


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
    print(f"\n{len(tests) - failed}/{len(tests)} tests OK")
    sys.exit(1 if failed else 0)

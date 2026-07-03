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


def test_validate_mapping_survives_llm_weird_shapes():
    # Régression : le LLM renvoie parfois des formes imbriquées/emballées -> ne doit JAMAIS crasher
    # (avant : `v in allowed` sur un dict -> TypeError unhashable type: 'dict').
    assert A._validate_mapping({"dep": None, "maps": {"field": "website"}}) == {"dep": None, "maps": "website"}
    assert A._validate_mapping({"mapping": {"dep": None, "maps": None}}) == {"dep": None, "maps": None}
    assert A._validate_mapping(["pas", "un", "dict"]) == {}
    assert A._validate_mapping(None) == {}


def test_extract_contact_keeps_email_only_if_in_source():
    text = "Contactez Camille Fournier au 06 12 34 56 78, camille@padel-attitude.fr"
    # LLM proposant un email HALLUCINÉ absent du texte -> doit être vidé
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

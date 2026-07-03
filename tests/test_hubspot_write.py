"""Tests offline de hubspot_write : payloads purs + dry-run n'écrit rien."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import hubspot_write as W  # noqa: E402


def test_build_payloads_hot_creates_deal_at_qualify():
    rec = {"company": "Padel Attitude", "domain": "padel-attitude.fr",
           "sport_category": "Padel", "number_of_courts": "8",
           "current_booking_system": "Aucun (papier/Excel)", "city": "Nantes",
           "email": "camille@padel-attitude.fr", "firstname": "Camille", "lastname": "Fournier"}
    p = W.build_payloads(rec)
    assert p["tier"] == "Hot"
    assert p["deal"]["properties"]["dealstage"] == "appointmentscheduled"
    assert p["deal"]["properties"]["pipeline"] == "default"
    assert p["deal"]["properties"]["hs_priority"] == "high"
    assert p["company"]["properties"]["name"] == "Padel Attitude"
    assert p["contact"]["properties"]["email"] == "camille@padel-attitude.fr"


def test_build_payloads_warm_has_no_deal():
    rec = {"company": "Petit Club", "domain": "petit.fr", "sport_category": "Tennis",
           "number_of_courts": "2", "current_booking_system": "Ten'Up (FFT)", "city": "Lyon"}
    p = W.build_payloads(rec)
    assert p["tier"] in ("Warm", "Cold")
    assert p["deal"] is None


def test_build_payloads_drops_invalid_enum_and_warns():
    # "Multi-sport" n'existe PAS dans la picklist HubSpot (c'est "Multi-raquettes") -> écarté + signalé
    rec = {"company": "Stade Municipal", "domain": "stade.fr", "sport_category": "Multi-sport",
           "number_of_courts": "12", "current_booking_system": "Aucun (papier/Excel)", "city": "Angers"}
    p = W.build_payloads(rec)
    assert "sport_category" not in p["company"]["properties"]      # valeur hors enum -> pas envoyée
    assert any("sport_category" in w for w in p["warnings"])       # tracé pour l'aperçu
    assert p["company"]["properties"]["number_of_courts"] == "12"  # les champs valides restent


def test_build_payloads_keeps_valid_enum_values():
    for val in ("Multi-raquettes", "Padel", "Beach volley", "Foot 5"):
        p = W.build_payloads({"company": "X", "sport_category": val,
                              "current_booking_system": "Gestion Sports"})
        assert p["company"]["properties"]["sport_category"] == val
        assert p["company"]["properties"]["current_booking_system"] == "Gestion Sports"
        assert p["warnings"] == []


def test_build_payloads_hot_deal_carries_rationale_description():
    rec = {"company": "Padel Attitude", "sport_category": "Padel", "number_of_courts": "8",
           "current_booking_system": "Aucun (papier/Excel)", "city": "Nantes",
           "deal_rationale": "Zone blanche : 8 terrains, aucun club Anybuddy -> cible prioritaire."}
    p = W.build_payloads(rec)
    assert p["tier"] == "Hot"
    assert p["deal"]["properties"]["description"].startswith("Zone blanche")


def test_create_lead_dry_run_writes_nothing():
    rec = {"company": "Padel Attitude", "domain": "padel-attitude.fr", "sport_category": "Padel",
           "number_of_courts": "8", "current_booking_system": "Aucun (papier/Excel)", "city": "Nantes"}
    orig = (W.requests.post, W.requests.patch, W.search_existing)

    def boom(*a, **k):
        raise AssertionError("dry-run NE DOIT PAS écrire")
    try:
        W.requests.post = boom
        W.requests.patch = boom
        W.search_existing = lambda *a, **k: None    # pas de doublon, pas de réseau
        rep = W.create_lead(rec, dry_run=True)
        assert rep["dry_run"] is True
        assert rep["would_create"]["company"] is True
        assert rep["would_create"]["deal"] is True   # Hot
    finally:
        W.requests.post, W.requests.patch, W.search_existing = orig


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

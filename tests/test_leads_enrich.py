"""Tests offline de leads_enrich : parsing + dégradé sans réseau/clé."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import leads_enrich as E  # noqa: E402


def test_parse_places_details():
    # Forme Places API (New) : objet 'place' avec nationalPhoneNumber / websiteUri.
    place = {"nationalPhoneNumber": "01 23 45 67 89", "websiteUri": "https://club.fr",
             "displayName": {"text": "Club"}}
    out = E._parse_places(place)
    assert out["phone"] == "+33123456789"
    assert out["website"] == "https://club.fr"


def test_parse_recherche_entreprises():
    payload = {"results": [{"nom_complet": "PADEL ATTITUDE", "siren": "123456789",
                            "siege": {"code_postal": "44000", "libelle_commune": "NANTES",
                                      "adresse": "1 RUE X 44000 NANTES"}}]}
    out = E._parse_sirene(payload)
    assert out["zip"] == "44000" and out["city"].lower() == "nantes"


def test_courts_from_res_reliable_match_only():
    import pandas as pd
    market = pd.DataFrame([
        {"inst_nom": "Padel Attitude", "slug": "padel-attitude", "inst_cp": "44000",
         "commune": "Nantes", "dep_code": "44", "courts": 6, "sport_category": "Padel"},
        {"inst_nom": "Tennis Club Lyon", "slug": "tennis-club-lyon", "inst_cp": "69003",
         "commune": "Lyon", "dep_code": "69", "courts": 9, "sport_category": "Tennis"},
    ])
    idx = E.build_market_index(market)
    # match fiable (nom fort + CP identique) -> terrains ET sport RES, source RES
    out = E.enrich_from_res(
        {"company": "Padel Attitude", "city": "Nantes", "zip": "44000",
         "number_of_courts": "", "sport_category": ""}, market, idx)
    assert out["number_of_courts"] == "6"
    assert out["sport_category"] == "Padel"
    assert out["_sources"]["number_of_courts"] == "RES"
    assert out["_sources"]["sport_category"] == "RES"
    # pas de match -> reste vide (jamais inventé)
    out2 = E.enrich_from_res(
        {"company": "Club Inconnu ZZZ", "city": "Paris", "zip": "75001", "number_of_courts": ""}, market, idx)
    assert out2.get("number_of_courts", "") == ""
    assert out2.get("sport_category", "") == ""
    # homonyme d'une AUTRE ville (nom identique, mauvaise commune) -> rejeté, rien rempli
    out_hom = E.enrich_from_res(
        {"company": "Padel Attitude", "city": "Bordeaux", "zip": "", "sport_category": ""}, market, idx)
    assert out_hom.get("sport_category", "") == ""
    # déjà renseigné -> on ne touche pas (terrains ET sport)
    out3 = E.enrich_from_res(
        {"company": "Padel Attitude", "city": "Nantes", "zip": "44000",
         "number_of_courts": "10", "sport_category": "Squash"}, market, idx)
    assert out3["number_of_courts"] == "10"
    assert out3["sport_category"] == "Squash"


def test_res_multisport_maps_to_valid_hubspot_enum():
    # RES "Multi-sport" -> jamais écrit tel quel (rejeté par HubSpot). Raquette seulement -> Multi-raquettes.
    racket = {"sport_category": "Multi-sport", "sports": ["Padel", "Tennis", "Squash"]}
    assert E._res_sport_to_hubspot(racket) == "Multi-raquettes"
    # complexe multi-sport NON-raquette (stade foot+basket) -> pas d'enum valide -> vide (jamais inventé)
    mixed = {"sport_category": "Multi-sport", "sports": ["Foot 5", "Basket", "Tennis"]}
    assert E._res_sport_to_hubspot(mixed) == ""
    # sport unique -> tel quel
    assert E._res_sport_to_hubspot({"sport_category": "Padel", "sports": ["Padel"]}) == "Padel"


def test_fetch_site_harvests_mailto_email():
    # L'email est dans un lien mailto (donc perdu par le strip) -> extraction déterministe le récupère.
    orig = E._fetch_one
    def fake(u):
        if u.rstrip("/").endswith("/contact"):
            return '<html><a href="mailto:jean@club.fr">Nous écrire</a></html>'
        if u.rstrip("/").endswith("club.fr"):
            return "<html>Bienvenue au club</html>"
        return ""
    try:
        E._fetch_one = fake
        text, email = E.fetch_site("https://club.fr", site_domain="club.fr", club_slug="le-club")
        assert email == "jean@club.fr"                # mailto récupéré malgré le strip
        assert "Bienvenue au club" in text            # l'accueil est dans le texte visible
    finally:
        E._fetch_one = orig


def test_harvest_email_ignores_placeholders_prefers_site_domain():
    raw = ['<p>yourname@somemail.com et contact@club-reel.fr sur le site</p>']
    assert E._harvest_email(raw, "club-reel.fr", "le-club") == "contact@club-reel.fr"
    # que du bidon -> rien
    assert E._harvest_email(['<p>example@example.com</p>'], "club-reel.fr", "le-club") == ""


def test_enrich_lead_no_network_is_graceful():
    # Sans clé Places + connecteurs coupés -> ne lève pas, renvoie le rec + _sources.
    rec = {"company": "Le Smash", "city": "Lyon", "domain": "lesmash.fr",
           "email": "", "phone": "", "address": "", "zip": "", "website": ""}
    orig = (E.geocode_ban, E.fetch_recherche_entreprises, E.fetch_google_places, E.fetch_site)
    try:
        E.geocode_ban = lambda q: (None, None, None, None, None)
        E.fetch_recherche_entreprises = lambda *a, **k: {}
        E.fetch_google_places = lambda *a, **k: {}
        E.fetch_site = lambda *a, **k: ("", "")
        out = E.enrich_lead(rec, places_key=None)
        assert "_sources" in out
        assert out["company"] == "Le Smash"
    finally:
        E.geocode_ban, E.fetch_recherche_entreprises, E.fetch_google_places, E.fetch_site = orig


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

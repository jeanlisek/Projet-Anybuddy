"""
backfill_geo_hubspot.py — Écrire les coordonnées dérivées DANS HubSpot (action humaine confirmée).

⚠️ SEUL endroit du projet qui ÉCRIT dans HubSpot. Hors de l'app (qui reste lecture seule).
Respecte CLAUDE.md #1 : aperçu (dry-run) -> confirmation humaine (--apply) -> écriture. Jamais auto.

Ce qu'il écrit, pour chaque club LOCALISÉ :
  - anybuddy_latitude, anybuddy_longitude  (propriétés custom, créées si besoin via --create-props)
  - city                                   (commune ; uniquement si le champ est VIDE côté HubSpot)
  - geo_precision                          = la VRAIE valeur du club : 'exact' (adresse RES/BAN précise)
                                             OU 'commune' (centre de ville deviné du nom). Le preview CSV
                                             expose la valeur réelle par club avant toute écriture.

Usage :
  python3 scripts/backfill_geo_hubspot.py                 # DRY-RUN : aperçu CSV, AUCUNE écriture
  python3 scripts/backfill_geo_hubspot.py --create-props  # crée les propriétés lat/long/geo_precision (écrit le SCHÉMA)
  python3 scripts/backfill_geo_hubspot.py --apply         # ÉCRIT les valeurs dans HubSpot (après ton OK)

Prérequis pour --apply / --create-props : le token HubSpot doit avoir le scope
`crm.objects.companies.write` (et `crm.schemas.companies.write` pour créer les propriétés).
Le token actuel est en LECTURE SEULE -> à élargir dans la Private App HubSpot d'abord.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from pipeline import build_clubs_layer, read_hubspot_companies, _load_token  # noqa: E402

BASE = "https://api.hubapi.com"
# hs_latitude / hs_longitude sont en LECTURE SEULE (HubSpot les calcule depuis l'adresse).
# On crée donc des propriétés CUSTOM (libellés distincts pour éviter tout conflit de label).
NEW_PROPS = [
    {"name": "anybuddy_latitude", "label": "Latitude (Anybuddy)", "type": "number", "fieldType": "number"},
    {"name": "anybuddy_longitude", "label": "Longitude (Anybuddy)", "type": "number", "fieldType": "number"},
    {"name": "geo_precision", "label": "Géo précision (Anybuddy)", "type": "string", "fieldType": "text"},
]
REPORTS = os.path.join(os.path.dirname(__file__), "..", "reports")


def _req(method, path, token, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode()), None
    except urllib.error.HTTPError as e:
        return None, {"status": e.code, "body": e.read().decode()[:300]}


def build_updates():
    """Joint clubs HubSpot (ville actuelle) + géo dérivée -> liste d'updates {id, props}."""
    mes_clubs, _ = build_clubs_layer(territory=None, use_cache=True)
    current_city = {c["company_id"]: c["city"] for _, c in read_hubspot_companies().iterrows()}
    located = mes_clubs[mes_clubs["geo_status"].isin(["plotted", "approx_commune"])]
    updates = []
    for _, c in located.iterrows():
        if c["lat"] is None:
            continue
        props = {"anybuddy_latitude": round(float(c["lat"]), 6),
                 "anybuddy_longitude": round(float(c["lon"]), 6),
                 "geo_precision": c["geo_precision"]}
        if c["commune"] and not str(current_city.get(c["company_id"], "")).strip():
            props["city"] = c["commune"]            # on ne remplit la ville que si VIDE
        updates.append({"id": c["company_id"], "name": c["name"], "properties": props})
    return updates


def dry_run(updates):
    os.makedirs(REPORTS, exist_ok=True)
    path = os.path.join(REPORTS, "hubspot_geo_backfill_preview.csv")
    import csv
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["company_id", "name", "anybuddy_latitude", "anybuddy_longitude", "city_si_vide", "geo_precision"])
        for u in updates:
            p = u["properties"]
            w.writerow([u["id"], u["name"], p["anybuddy_latitude"], p["anybuddy_longitude"],
                        p.get("city", ""), p["geo_precision"]])
    print(f"DRY-RUN — {len(updates)} clubs seraient mis à jour (AUCUNE écriture HubSpot).")
    print(f"Aperçu complet : {path}")
    print("\nExtrait :")
    for u in updates[:8]:
        p = u["properties"]
        print(f"  {u['name']:30s} -> lat={p['anybuddy_latitude']}, lon={p['anybuddy_longitude']}, "
              f"city={p.get('city', '(déjà remplie)')}")
    print("\nPour créer les propriétés : --create-props   |   pour écrire : --apply")


def create_props(token):
    for p in NEW_PROPS:
        body = {**p, "groupName": "companyinformation"}
        _, err = _req("POST", "/crm/v3/properties/companies", token, body)
        if err and err["status"] == 409:
            print(f"  propriété '{p['name']}' existe déjà ✓")
        elif err:
            print(f"  ✗ création '{p['name']}' échouée : {err['status']} {err['body']}")
            return False
        else:
            print(f"  propriété '{p['name']}' créée ✓")
    return True


def apply_updates(updates, token):
    # batch update par paquets de 100 (API HubSpot)
    ok, failed_ids = 0, []
    for i in range(0, len(updates), 100):
        chunk = updates[i:i + 100]
        body = {"inputs": [{"id": u["id"], "properties": u["properties"]} for u in chunk]}
        _, err = _req("POST", "/crm/v3/objects/companies/batch/update", token, body)
        if err:
            print(f"  ✗ paquet {i}-{i+len(chunk)} : {err['status']} {err['body']}")
            failed_ids += [u["id"] for u in chunk]
            if err["status"] in (401, 403):
                print("  → le token n'a probablement pas le scope crm.objects.companies.write.")
                break
        else:
            ok += len(chunk)
        time.sleep(0.3)
    print(f"{'✅' if ok == len(updates) else '⚠️'} {ok}/{len(updates)} clubs mis à jour dans HubSpot.")
    if failed_ids:
        print(f"  NON écrits ({len(failed_ids)}) : {', '.join(map(str, failed_ids[:20]))}"
              + (" …" if len(failed_ids) > 20 else ""))
        sys.exit(1)                                  # échec partiel -> code de sortie non nul
    return ok


def main():
    args = set(sys.argv[1:])
    token = _load_token()
    updates = build_updates()
    if "--create-props" in args:
        print("Création des propriétés (écrit le schéma HubSpot) :")
        create_props(token)
        return
    if "--apply" in args:
        print(f"ÉCRITURE de {len(updates)} clubs dans HubSpot…")
        apply_updates(updates, token)
        return
    dry_run(updates)


if __name__ == "__main__":
    main()

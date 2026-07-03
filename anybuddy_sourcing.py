"""
anybuddy_sourcing.py — Couche « marché total » (RES / data-es, Opendatasoft v2.1).

Source UNIQUE du sourcing RES pour le cockpit. Lecture seule, déterministe (pas de LLM).
- Les 7 sports proposés par Anybuddy (Tennis, Padel, Badminton, Squash, Basket, Beach volley, Foot 5),
  national, filtre territoire optionnel. Padel reste mis en avant côté carte (CLAUDE.md #5).
- Coordonnées NATIVES RES (`equip_coordonnees` = {'lon','lat'}), JAMAIS re-géocodées ici.
- Agrège les équipements en installations (clé stable = `inst_numero`), compte les terrains.
- Endpoint /exports (pas de cap 10k) + retry + cache disque (le marché ne bouge pas à chaque reload).

Schéma RES réel (vérifié) : inst_numero, inst_nom, inst_adresse, inst_cp, new_name (commune),
dep_code, reg_nom, aps_name (liste de sports), equip_coordonnees ({'lon','lat'}).

Source : Ministère des Sports — Data ES (RES). Licence Ouverte / Etalab 2.0.
"""
import json
import os
import time
import unicodedata
import warnings

import requests
import pandas as pd

DATASET = "https://equipements.sports.gouv.fr/api/explore/v2.1/catalog/datasets/data-es"

# Les 7 sports proposés par Anybuddy -> libellé exact RES `aps_name` (vérifié sur l'API).
# NB granularité RES : "Foot 5" et "Beach volley" ne sont pas isolés (libellés groupés
# football/futsal et volley/beach) -> à raffiner plus tard si besoin (equip_type).
ANYBUDDY_SPORTS = {
    "Tennis": "Tennis",
    "Padel": "Padel",
    "Badminton": "Badminton",
    "Squash": "Squash",
    "Basket": "Basket-Ball",
    "Beach volley": "Volley-ball / Volley-ball de plage (beach-volley) / Green-Volley",
    "Foot 5": "Football / Football en salle (Futsal)",
}
RES_LABELS = list(ANYBUDDY_SPORTS.values())          # libellés RES à filtrer
RES_TO_AB = {v: k for k, v in ANYBUDDY_SPORTS.items()}  # libellé RES -> sport Anybuddy
SPORT_NAMES = set(ANYBUDDY_SPORTS.keys())            # sports Anybuddy (étiquettes courtes)
PRIORITY_SPORT = "Padel"                             # mis en avant sur la carte (CLAUDE.md #5)

SELECT = ",".join([
    "inst_numero", "inst_nom", "inst_adresse", "inst_cp",
    "new_name", "dep_code", "reg_nom", "aps_name", "equip_coordonnees",
])
CACHE_DIR = os.path.join(os.path.dirname(__file__), ".cache")
CACHE_TTL = 7 * 24 * 3600          # 7 jours — le RES bouge lentement
RATE_LIMIT_S = 1.1                  # respect API publique (CLAUDE.md)
RETRIES = 3


# --------------------------------------------------------------------------
# Normalisation (partagée avec le matching de pipeline.py)
# --------------------------------------------------------------------------
def slug(s):
    """Minuscule, sans accents, alphanum -> tirets. Clé de comparaison de noms."""
    s = unicodedata.normalize("NFD", str(s or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower()
    out, prev_dash = [], False
    for c in s:
        if c.isalnum():
            out.append(c); prev_dash = False
        elif not prev_dash:
            out.append("-"); prev_dash = True
    return "".join(out).strip("-")


# --------------------------------------------------------------------------
# Garde-fou coordonnées
# --------------------------------------------------------------------------
def in_france(lat, lon):
    """BBox France métropolitaine — filtre de REJET uniquement, jamais pour deviner l'ordre."""
    return (lat is not None and lon is not None
            and 41.0 <= lat <= 51.5 and -5.5 <= lon <= 9.7)


def parse_coord(c):
    """`equip_coordonnees` RES = dict {'lon','lat'} (clés nommées -> aucun risque de swap).
    Retourne (lat, lon) validés, sinon (None, None). Jamais de coordonnée inventée."""
    if isinstance(c, dict):
        try:
            lat = float(c.get("lat"))
            lon = float(c.get("lon", c.get("lng")))
        except (TypeError, ValueError):
            return None, None
        return (lat, lon) if in_france(lat, lon) else (None, None)
    return None, None


def insee_to_dep(citycode, postcode=""):
    """Code INSEE commune -> dep_code au FORMAT RES : '1'..'9' SANS zéro initial,
    Corse '2A'/'2B', DOM '971'..'988'. Fallback sur le code postal. None si indéterminé."""
    cc = str(citycode or "")
    if cc[:2] in ("2A", "2B"):
        return cc[:2]
    if cc[:2] in ("97", "98"):
        return cc[:3]
    if cc[:2].isdigit():
        return str(int(cc[:2]))            # '01' -> '1', '69' -> '69'
    cp = str(postcode or "")
    if cp[:2] in ("97", "98"):
        return cp[:3]
    if cp[:2].isdigit():
        return str(int(cp[:2]))
    return None


# --------------------------------------------------------------------------
# Téléchargement RES (/exports, avec cache)
# --------------------------------------------------------------------------
def _where_clause(territory=None):
    sports = ",".join(f'"{s}"' for s in RES_LABELS)
    where = f"aps_name in ({sports})"
    if territory and territory.get("dep"):
        where += f' and dep_code="{territory["dep"]}"'
    return where


def _cache_path(territory):
    key = (territory or {}).get("dep", "national")
    return os.path.join(CACHE_DIR, f"res_racket_{key}.json")


def _read_cache(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def fetch_res_equipments(territory=None, use_cache=True):
    """Tous les équipements raquette via /exports/json (1 ligne = 1 équipement). Liste de dicts."""
    path = _cache_path(territory)
    # Cache frais (< TTL) -> on l'utilise tel quel : le marché RES bouge lentement.
    if use_cache and os.path.exists(path) and (time.time() - os.path.getmtime(path) < CACHE_TTL):
        return _read_cache(path)

    url = f"{DATASET}/exports/json"
    params = {"where": _where_clause(territory), "select": SELECT}
    last_err = None
    for attempt in range(RETRIES):
        try:
            resp = requests.get(url, params=params, timeout=120)
            if resp.status_code == 200:
                rows = resp.json()
                os.makedirs(CACHE_DIR, exist_ok=True)
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(rows, f)
                os.replace(tmp, path)                 # écriture atomique (pas de cache tronqué)
                return rows
            last_err = f"HTTP {resp.status_code}"
        except requests.RequestException as e:
            last_err = str(e)
        time.sleep(RATE_LIMIT_S * (attempt + 1))

    # Filet offline : API injoignable -> on se rabat sur le cache existant MÊME périmé
    # (mieux qu'un crash ; le RES bouge lentement). Aucune donnée inventée, juste du cache réel.
    if use_cache and os.path.exists(path):
        warnings.warn(
            f"RES injoignable ({last_err}) -> cache périmé réutilisé : {os.path.basename(path)}",
            stacklevel=2,
        )
        return _read_cache(path)
    raise RuntimeError(
        f"Échec sourcing RES ({last_err}) — territoire={territory}, aucun cache de secours"
    )


# --------------------------------------------------------------------------
# Agrégation équipements -> installations (clubs)
# --------------------------------------------------------------------------
def aggregate_installations(rows):
    """Regroupe par `inst_numero`, compte les terrains raquette, garde la coord native.
    Retourne un DataFrame = couche « marché total » + index de matching."""
    groups = {}
    for r in rows:
        # mappe les libellés RES -> sports Anybuddy ; ignore les disciplines hors catalogue
        sports = [RES_TO_AB[s] for s in (r.get("aps_name") or []) if s in RES_TO_AB]
        if not sports:
            continue
        key = r.get("inst_numero") or f"{slug(r.get('inst_nom'))}|{r.get('inst_cp')}"
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "res_key": key,
                "inst_nom": r.get("inst_nom", ""),
                "inst_cp": str(r.get("inst_cp") or ""),
                "commune": r.get("new_name", ""),
                "dep_code": str(r.get("dep_code") or ""),
                "reg_nom": r.get("reg_nom", ""),
                "courts": 0,
                "courts_by_sport": {},
                "lat": None, "lon": None,
            }
        g["courts"] += 1
        for s in sports:
            g["courts_by_sport"][s] = g["courts_by_sport"].get(s, 0) + 1
        lat, lon = parse_coord(r.get("equip_coordonnees"))
        if lat is not None and g["lat"] is None:      # 1re coord valide de l'installation
            g["lat"], g["lon"] = lat, lon

    records = []
    for g in groups.values():
        sports_present = sorted(g["courts_by_sport"].keys())
        sport_category = sports_present[0] if len(sports_present) == 1 else "Multi-sport"
        records.append({
            "res_key": g["res_key"],
            "inst_nom": g["inst_nom"],
            "slug": slug(g["inst_nom"]),
            "inst_cp": g["inst_cp"],
            "commune": g["commune"],
            "dep_code": g["dep_code"],
            "reg_nom": g["reg_nom"],
            "lat": g["lat"], "lon": g["lon"],
            "has_coord": g["lat"] is not None,
            "sports": sports_present,
            "sport_category": sport_category,
            "courts": g["courts"],
        })
    return pd.DataFrame.from_records(records)


def get_market(territory=None, use_cache=True):
    """Point d'entrée : couche « marché total » RES (installations racket agrégées).
    `territory` = {'dep': '75'} pour filtrer un département, None = national."""
    rows = fetch_res_equipments(territory=territory, use_cache=use_cache)
    return aggregate_installations(rows)


if __name__ == "__main__":
    # Smoke : Paris intra-muros (dep 75) pour rester rapide.
    df = get_market(territory={"dep": "75"}, use_cache=False)
    print(f"Installations Anybuddy (7 sports, dep 75) : {len(df)}")
    print(f"  avec coord native : {int(df['has_coord'].sum())}/{len(df)}")
    print(f"  terrains totaux   : {int(df['courts'].sum())}")
    print("  par sport_category :")
    print(df["sport_category"].value_counts().to_string())
    print("\n  Source : Ministère des Sports — Data ES (RES).")
    cols = ["inst_nom", "inst_cp", "commune", "sport_category", "courts", "lat", "lon"]
    print(df[cols].head(8).to_string(index=False))

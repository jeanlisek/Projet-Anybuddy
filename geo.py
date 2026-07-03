"""
geo.py — Couche géo avancée du cockpit (LECTURE SEULE, aucune coordonnée inventée).

Regroupe les outils « zones blanches robustes » :
  #2  H3 (Uber)        : maille la France en hexagones, agrège terrains RES vs clubs Anybuddy
                         par cellule -> couverture multi-échelle propre (le vrai moteur).
  #3  GeoPandas sjoin  : rattache un point (lat/lon) à son département RÉEL (fini « je devine »).
  #4  Contours DINUM   : GeoJSON départements (france-geojson, ODbL) -> sjoin + fond choroplèthe.
  #6  API Géo reverse  : lat/lon -> commune INSEE via geo.api.gouv.fr (officiel).

Toutes les dépendances lourdes (h3, geopandas, shapely) sont importées PARESSEUSEMENT :
l'app démarre même si l'une manque (chaque fonction lève/retourne proprement).

Sources : france-geojson (Grégoire David, ODbL) · API Géo & BAN (DINUM/Etalab).
"""
import json
import os
import time

import pandas as pd
import requests

CACHE_DIR = os.path.join(os.path.dirname(__file__), ".cache")
DEPT_GEOJSON_URL = (
    "https://raw.githubusercontent.com/gregoiredavid/france-geojson/master/"
    "departements-version-simplifiee.geojson"
)
DEPT_CACHE = os.path.join(CACHE_DIR, "departements.geojson")
GEO_API = "https://geo.api.gouv.fr/communes"
CONTOUR_TTL = 30 * 24 * 3600       # contours administratifs : ~stables, cache 30 j

DEFAULT_H3_RES = 6                  # ~36 km²/hex : bonne maille zones blanches à l'échelle France
WZ_MIN_COURTS = 8                  # cellule « dense » au sens marché (aligné pipeline.compute_white_zones)


# --------------------------------------------------------------------------
# Normalisation département -> FORMAT RES ('1'..'9' sans zéro, '2A'/'2B', '97x')
# --------------------------------------------------------------------------
def norm_dep(code):
    c = str(code or "").strip().upper()
    if c[:2] in ("2A", "2B"):
        return c[:2]
    if c[:2] in ("97", "98"):
        return c[:3]
    if c.isdigit():
        return str(int(c))
    return c or None


# --------------------------------------------------------------------------
# #4 Contours officiels (cache disque)
# --------------------------------------------------------------------------
def _download_cached(url, path, ttl=CONTOUR_TTL):
    if os.path.exists(path) and (time.time() - os.path.getmtime(path) < ttl):
        return path
    r = requests.get(url, timeout=120)
    r.raise_for_status()
    os.makedirs(CACHE_DIR, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(r.text)
    os.replace(tmp, path)             # écriture atomique
    return path


def load_departements_geojson():
    """GeoJSON des départements (france-geojson simplifié). Propriété clé : 'code' ('01','2A','971')."""
    path = _download_cached(DEPT_GEOJSON_URL, DEPT_CACHE)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------------------
# #3 GeoPandas — sjoin point -> département RÉEL
# --------------------------------------------------------------------------
def assign_departement(df, lat_col="lat", lon_col="lon"):
    """Rattache chaque point à son département RÉEL (point-in-polygon vectorisé GeoPandas).
    Retourne une copie de df + colonne `dep_sjoin` (format RES). Points sans coord -> None.
    Ne fabrique rien : si le point n'est dans aucun polygone, dep_sjoin reste None."""
    import geopandas as gpd
    from shapely.geometry import Point

    out = df.copy()
    out["dep_sjoin"] = None
    mask = out[lat_col].notna() & out[lon_col].notna()
    if not mask.any():
        return out

    deps = gpd.GeoDataFrame.from_features(load_departements_geojson()["features"], crs="EPSG:4326")
    pts = gpd.GeoDataFrame(
        out.loc[mask, []].copy(),
        geometry=[Point(lo, la) for lo, la in zip(out.loc[mask, lon_col], out.loc[mask, lat_col])],
        crs="EPSG:4326",
    )
    joined = gpd.sjoin(pts, deps[["code", "geometry"]], how="left", predicate="within")
    joined = joined[~joined.index.duplicated(keep="first")]    # frontières : garde 1 département
    out.loc[mask, "dep_sjoin"] = joined["code"].map(norm_dep).values
    return out


# --------------------------------------------------------------------------
# #6 API Géo — reverse geocode lat/lon -> commune INSEE
# --------------------------------------------------------------------------
def reverse_commune(lat, lon):
    """(lat, lon) -> (commune, code_insee, dep RES) via API Géo officielle. (None, None, None) si échec.
    Dérive une commune depuis des coords RÉELLES — n'invente aucune coordonnée."""
    try:
        r = requests.get(GEO_API, params={"lat": lat, "lon": lon,
                                          "fields": "nom,code,codeDepartement", "format": "json"},
                         timeout=15)
        if r.status_code == 200:
            arr = r.json()
            if arr:
                c = arr[0]
                return c.get("nom"), c.get("code"), norm_dep(c.get("codeDepartement"))
    except (requests.RequestException, ValueError):
        pass
    return None, None, None


def enrich_geo(clubs_df):
    """Renforce la couche « mes clubs » avec la géo réelle (best-effort, jamais bloquant) :
    - `dep` manquant mais coords présentes -> sjoin GeoPandas (#3).
    - `commune` manquante mais coords présentes -> reverse API Géo (#6, ponctuel).
    Retourne une copie ; en cas d'échec (lib/offline) renvoie clubs_df inchangé."""
    if not len(clubs_df) or "lat" not in clubs_df:
        return clubs_df
    out = clubs_df.copy()
    try:
        out = assign_departement(out)
        miss = out["dep"].astype(str).str.strip().isin(["", "None", "nan"]) & out["dep_sjoin"].notna()
        out.loc[miss, "dep"] = out.loc[miss, "dep_sjoin"]
        out = out.drop(columns=["dep_sjoin"])
    except Exception:
        pass
    try:
        need = out["lat"].notna() & out.get("commune", pd.Series("", index=out.index)).astype(str).str.strip().eq("")
        for idx in out[need].index[:50]:               # plafond : reverse ponctuel, pas un batch massif
            nom, _, dep = reverse_commune(out.at[idx, "lat"], out.at[idx, "lon"])
            if nom:
                out.at[idx, "commune"] = nom
                if not str(out.at[idx, "dep"]).strip():
                    out.at[idx, "dep"] = dep or out.at[idx, "dep"]
    except Exception:
        pass
    return out


# --------------------------------------------------------------------------
# #2 H3 — zones blanches hexagonales (marché RES vs présence Anybuddy)
# --------------------------------------------------------------------------
def _valid_latlon(lat, lon):
    return lat is not None and lon is not None and not pd.isna(lat) and not pd.isna(lon)


def h3_white_zones(res_df, clubs_df, resolution=DEFAULT_H3_RES, min_courts=WZ_MIN_COURTS):
    """Agrège le marché RES et les clubs Anybuddy par cellule H3. Retourne un DataFrame :
    h3, lat, lon (centre), res_installations, res_courts, anybuddy, coverage_pct, white_zone.
    Une zone blanche = cellule dense en terrains RES (>= min_courts) SANS aucun club Anybuddy."""
    import h3

    cells = {}
    for lat, lon, courts in zip(res_df.get("lat", []), res_df.get("lon", []), res_df.get("courts", [])):
        if not _valid_latlon(lat, lon):
            continue
        h = h3.latlng_to_cell(float(lat), float(lon), resolution)
        c = cells.setdefault(h, {"res_courts": 0, "res_installations": 0, "anybuddy": 0})
        c["res_courts"] += int(courts or 0)
        c["res_installations"] += 1

    located = clubs_df
    if "geo_status" in clubs_df:
        located = clubs_df[clubs_df["geo_status"].isin(["plotted", "approx_commune"])]
    for lat, lon in zip(located.get("lat", []), located.get("lon", [])):
        if not _valid_latlon(lat, lon):
            continue
        h = h3.latlng_to_cell(float(lat), float(lon), resolution)
        cells.setdefault(h, {"res_courts": 0, "res_installations": 0, "anybuddy": 0})["anybuddy"] += 1

    rows = []
    for h, c in cells.items():
        lat, lon = h3.cell_to_latlng(h)
        cov = (c["anybuddy"] / c["res_installations"] * 100) if c["res_installations"] else 0.0
        rows.append({
            "h3": h, "lat": lat, "lon": lon,
            "res_installations": c["res_installations"], "res_courts": c["res_courts"],
            "anybuddy": c["anybuddy"], "coverage_pct": round(min(cov, 100), 1),
            "white_zone": bool(c["anybuddy"] == 0 and c["res_courts"] >= min_courts),
        })
    return pd.DataFrame(rows, columns=["h3", "lat", "lon", "res_installations", "res_courts",
                                       "anybuddy", "coverage_pct", "white_zone"])


def h3_geojson(cells_df):
    """FeatureCollection des hexagones H3 (id = index H3) pour go.Choroplethmap."""
    import h3

    feats = []
    for h in cells_df["h3"]:
        boundary = h3.cell_to_boundary(h)                 # h3 v4 -> [(lat, lon), ...]
        ring = [[lon, lat] for lat, lon in boundary]      # GeoJSON = [lon, lat]
        ring.append(ring[0])
        feats.append({"type": "Feature", "id": h, "properties": {"h3": h},
                      "geometry": {"type": "Polygon", "coordinates": [ring]}})
    return {"type": "FeatureCollection", "features": feats}


# --------------------------------------------------------------------------
# #4 Choroplèthe couverture par département (à partir des zones blanches communales)
# --------------------------------------------------------------------------
def coverage_by_departement(wz_communes):
    """Agrège compute_white_zones (maille commune) au niveau DÉPARTEMENT pour le choroplèthe.
    Retourne dep (RES), coverage_pct (% de communes couvertes), res_courts, n_white."""
    if not len(wz_communes):
        return pd.DataFrame(columns=["dep", "coverage_pct", "res_courts", "communes", "n_white"])
    df = wz_communes.copy()
    df["dep"] = df["dep_code"].map(norm_dep)
    g = df.groupby("dep", as_index=False).agg(
        res_courts=("res_courts", "sum"),
        communes=("commune", "nunique"),
        communes_present=("anybuddy", "sum"),
        n_white=("white_zone", "sum"),
    )
    g["coverage_pct"] = (g["communes_present"] / g["communes"] * 100).round(1).clip(upper=100)
    g["n_white"] = g["n_white"].astype(int)
    return g[["dep", "coverage_pct", "res_courts", "communes", "n_white"]]


if __name__ == "__main__":
    # Smoke H3 hors-ligne (pas de réseau) sur quelques points.
    res = pd.DataFrame({"res_key": ["a", "b", "c"], "lat": [48.85, 48.86, 45.76],
                        "lon": [2.35, 2.36, 4.83], "courts": [10, 5, 12]})
    clubs = pd.DataFrame({"lat": [48.85], "lon": [2.35], "geo_status": ["plotted"]})
    cells = h3_white_zones(res, clubs, resolution=6)
    print("Cellules H3 :", len(cells))
    print(cells.to_string(index=False))
    print("GeoJSON features :", len(h3_geojson(cells)["features"]))

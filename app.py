"""
app.py — ANYBUDDY OS · Cockpit d'acquisition (couche offre).
On garde la coque (thème sombre, Plotly) ; on change le moteur :
- lecture HubSpot live (mes clubs) + marché total RES + zones blanches,
- UI en onglets : Carte / Zones blanches / Top cibles / Données,
- carte clusterisée (#1 Plotly natif, #8 vue Folium), zones blanches H3 + choroplèthe (#2/#4),
- scoring remplissage réel (fini le hack « GPS présent -> Hot »).
App en LECTURE SEULE sur HubSpot. Source marché : Ministère des Sports — Data ES (RES). Tuiles © OpenStreetMap.
"""
import math
import os

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from pipeline import build_clubs_layer, compute_white_zones, top_targets, commune_market_context
from anybuddy_sourcing import ANYBUDDY_SPORTS, PRIORITY_SPORT, insee_to_dep
from copilote import interpret
import geo
import leads_onboarding as lo
from leads_enrich import enrich_lead
from hubspot_write import create_lead

st.set_page_config(page_title="Anybuddy OS", layout="wide", initial_sidebar_state="expanded")

SPORT_COLORS = {
    "Padel": "#FF3366",            # priorité (CLAUDE.md #5)
    "Tennis": "#00C4FF",
    "Badminton": "#FFD600",
    "Squash": "#A66CFF",
    "Basket": "#FF8C42",
    "Beach volley": "#2EE6A8",
    "Foot 5": "#7CFC00",
    "Multi-sport": "#FFFFFF",
}

st.markdown("""
    <style>
        @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@300;400;500;600;700&display=swap');
        html, body, [class*="css"], .stMarkdown { font-family: 'Plus Jakarta Sans', sans-serif !important; }
        #MainMenu, header, footer, [data-testid="stHeader"] {visibility: hidden; display: none;}
        .stApp { background-color: #050505; color: #FAFAFA; }
        [data-testid="stSidebar"] { background-color: #0A0A0A; border-right: 1px solid #1A1A1A; padding-top: 2rem; min-width: 255px !important; }
        [data-testid="stSidebarCollapseButton"] { display: none !important; }  /* sidebar toujours visible */
        .block-container { padding-top: 2.2rem; }
        /* KPIs en cartes */
        .kpi-container { display: flex; gap: 1rem; margin-top: 0.5rem; margin-bottom: 0.5rem; flex-wrap: wrap; }
        .custom-kpi { flex: 1; min-width: 130px; display: flex; flex-direction: column; gap: 0.4rem;
                      background: linear-gradient(160deg,#0E0E0E,#080808); border: 1px solid #1A1A1A;
                      border-radius: 14px; padding: 1rem 1.2rem; }
        .custom-kpi.accent { border-color: #FF3366; box-shadow: 0 0 0 1px rgba(255,51,102,0.25) inset; }
        .kpi-title { font-size: 0.68rem; text-transform: uppercase; letter-spacing: 0.1em; color: #888; font-weight: 600; }
        .kpi-number { font-size: 2.3rem; font-weight: 300; color: #FFF; line-height: 1; letter-spacing: -0.05em; }
        .section-title { font-size: 1.05rem; font-weight: 600; color: #FFF; margin-top: 0.6rem; margin-bottom: 0.8rem; }
        /* Onglets sombres */
        [data-testid="stTabs"] [data-baseweb="tab-list"] { gap: 0.4rem; border-bottom: 1px solid #1A1A1A; }
        [data-testid="stTabs"] [data-baseweb="tab"] { background: transparent; color: #888; border-radius: 8px 8px 0 0;
                                                      padding: 0.5rem 1.1rem; font-weight: 600; font-size: 0.9rem; }
        [data-testid="stTabs"] [aria-selected="true"] { background: #0E0E0E; color: #FFF; border-bottom: 2px solid #FF3366; }
        .legend-chip { display:inline-flex; align-items:center; gap:0.35rem; margin-right:0.9rem; font-size:0.78rem; color:#BBB; }
        .legend-dot { width:10px; height:10px; border-radius:50%; display:inline-block; }
    </style>
""", unsafe_allow_html=True)


# --------------------------------------------------------------------------
# Chargement (caché) — lecture HubSpot + RES, une fois
# --------------------------------------------------------------------------
@st.cache_data(show_spinner="Lecture HubSpot + sourcing RES…")
def load_cockpit():
    mes_clubs, res_df = build_clubs_layer(territory=None, use_cache=True)
    return mes_clubs, res_df


def primary_sport(sport_category):
    for s in str(sport_category or "").replace(";", ",").split(","):
        s = s.strip()
        if s in SPORT_COLORS:
            return s
    return "Multi-sport"


def spread_same_commune(df, radius_deg=0.012):
    """Dispersion VISUELLE (anneau, déterministe) des clubs partageant le même point
    de commune, pour les distinguer à l'écran. N'altère PAS la donnée réelle : on ajoute
    juste des colonnes d'affichage disp_lat/disp_lon."""
    df = df.copy()
    if not len(df):
        df["disp_lat"], df["disp_lon"] = df.get("lat"), df.get("lon")
        return df
    key = df["lat"].round(4).astype(str) + "," + df["lon"].round(4).astype(str)
    sizes = key.value_counts().to_dict()
    seen, dlat, dlon = {}, [], []
    for la, lo, k in zip(df["lat"], df["lon"], key):
        n = sizes[k]
        i = seen.get(k, 0)
        seen[k] = i + 1
        if n == 1:
            dlat.append(la)
            dlon.append(lo)
        else:                                    # anneau autour du centre commune
            ang = 2 * math.pi * i / n
            dlat.append(la + radius_deg * math.cos(ang))
            dlon.append(lo + radius_deg * math.sin(ang) / max(math.cos(math.radians(la)), 0.1))
    df["disp_lat"], df["disp_lon"] = dlat, dlon
    return df


try:
    mes_clubs, res_df = load_cockpit()
except Exception as e:
    st.error(f"Chargement impossible : {e}")
    st.stop()

mes_clubs = mes_clubs.copy()
mes_clubs["sport_primary"] = mes_clubs["sport_category"].map(primary_sport)


def _clear_cop():
    st.session_state["cop_q"] = ""   # vidé via callback (avant ré-instanciation du widget)


# --------------------------------------------------------------------------
# Sidebar — filtres territoire + sport + copilote
# --------------------------------------------------------------------------
with st.sidebar:
    st.markdown("<h2 style='font-weight:700;font-size:1.2rem;letter-spacing:-0.05em;'>ANYBUDDY OS</h2>", unsafe_allow_html=True)
    st.markdown("<p style='color:#666;font-size:0.8rem;text-transform:uppercase;letter-spacing:0.1em;'>Cockpit d'acquisition</p><br>", unsafe_allow_html=True)

    deps = sorted(d for d in res_df["dep_code"].dropna().unique() if d)
    territory = st.selectbox("Territoire", ["France entière"] + deps, index=0)

    all_sports = list(ANYBUDDY_SPORTS.keys())
    sports = st.multiselect("Sports", all_sports, default=all_sports)

    st.markdown("<br><p style='color:#888;font-size:0.8rem;text-transform:uppercase;letter-spacing:0.1em;'>🤖 Copilote</p>", unsafe_allow_html=True)
    cop_q = st.text_input("Copilote", placeholder="padel sans résa en ligne près de Lyon",
                          label_visibility="collapsed", key="cop_q")
    if cop_q and cop_q.strip():
        st.caption("🤖 Copilote actif : il pilote le territoire et le sport (la sélection ci-dessus est ignorée).")
        st.button("✖ Revenir aux filtres manuels", on_click=_clear_cop)

    st.markdown("<br><p style='color:#444;font-size:0.72rem;'>Source marché : Ministère des Sports — Data ES (RES).<br>Tuiles © OpenStreetMap. Lecture seule HubSpot.</p>", unsafe_allow_html=True)


@st.cache_data(show_spinner="Le copilote réfléchit…")
def cached_interpret(q):
    return interpret(q)

sel_sports = set(sports) if sports else set(ANYBUDDY_SPORTS.keys())

# --- Copilote (Lusser : IA propose -> validé -> on applique des filtres) ---
cop = cached_interpret(cop_q) if cop_q and cop_q.strip() else None
territory_eff = cop["dep"] if (cop and cop["dep"]) else territory
sel_sports_eff = set(cop["sports"]) if (cop and cop["sports"]) else sel_sports
booking_need = bool(cop and cop["sans_resa_en_ligne"])

# --- Application des filtres ---
res_f = res_df if territory_eff in (None, "France entière") else res_df[res_df["dep_code"] == territory_eff]
res_f = res_f[res_f["sports"].map(lambda ss: bool(set(ss) & sel_sports_eff))]

clubs_in = mes_clubs[mes_clubs["scope"] == "anybuddy"]
clubs_f = clubs_in[clubs_in["sport_primary"].isin(sel_sports_eff | {"Multi-sport"})]
if territory_eff not in (None, "France entière"):   # restreindre les clubs au département affiché
    clubs_f = clubs_f[clubs_f["dep"].astype(str) == str(territory_eff)]
if booking_need:  # « sans résa en ligne » = besoin de remplissage max ; s'applique aux clubs Anybuddy
    clubs_f = clubs_f[clubs_f["current_booking_system"].fillna("").str.strip().str.lower()
                      .isin(["", "aucun (papier/excel)", "aucun"])]
plotted = spread_same_commune(clubs_f[clubs_f["lat"].notna()].copy())  # dispersion visuelle intra-commune

wz = compute_white_zones(res_f, clubs_f)
targets = top_targets(res_f, clubs_f, wz, n=15)

# --- Centre / zoom partagés ---
res_geo = res_f[res_f["has_coord"]].copy()
res_geo["sport_primary"] = res_geo["sport_category"].map(primary_sport)
if territory_eff not in (None, "France entière") and len(res_geo):
    center, zoom = {"lat": float(res_geo["lat"].mean()), "lon": float(res_geo["lon"].mean())}, 9.5
else:
    center, zoom = {"lat": 46.6, "lon": 2.4}, 4.6

territory_label = "France entière" if territory_eff in (None, "France entière") else f"dép. {territory_eff}"


# --------------------------------------------------------------------------
# Constructeurs de cartes
# --------------------------------------------------------------------------
def add_clubs_layer(fig):
    """Couche « mes clubs » par-dessus : taille = terrains, padel mis en avant (+12)."""
    for status, opacity in [("plotted", 1.0), ("approx_commune", 0.92)]:
        sub = plotted[plotted["geo_status"] == status]
        if not len(sub):
            continue
        courts = pd.to_numeric(sub["number_of_courts"], errors="coerce").fillna(1)
        sizes = [20 + min(int(c), 22) + (12 if s == PRIORITY_SPORT else 0)
                 for c, s in zip(courts, sub["sport_primary"])]
        fig.add_trace(go.Scattermap(
            lat=sub["disp_lat"], lon=sub["disp_lon"], mode="markers",
            marker=dict(size=sizes,
                        color=[SPORT_COLORS.get(s, "#FFF") for s in sub["sport_primary"]],
                        opacity=opacity),
            text=[f"{n} — {s} · {t} 🔥 · {int(c)} terrains"
                  f"{' (localisation approx. commune)' if status == 'approx_commune' else ''}"
                  for n, s, t, c in zip(sub["name"], sub["sport_primary"], sub["tier"], courts)],
            hoverinfo="text",
            name="Mes clubs" if status == "plotted" else "Mes clubs (approx. commune)",
        ))


def build_plotly_map(market_mode):
    """Carte 2 couches Plotly. market_mode = 'clusters' (#1) ou 'densite'."""
    fig = go.Figure()
    if len(res_geo) and market_mode == "densite":
        fig.add_trace(go.Densitymap(
            lat=res_geo["lat"], lon=res_geo["lon"], z=res_geo["courts"],
            radius=12, colorscale="Blues", opacity=0.5, showscale=False, hoverinfo="skip",
            name="Marché RES (densité)"))
    elif len(res_geo):
        # #1 clustering Plotly natif : badges « N clubs » par sport, dépliables au zoom.
        for sport in [s for s in SPORT_COLORS if s in set(res_geo["sport_primary"])]:
            ms = res_geo[res_geo["sport_primary"] == sport]
            fig.add_trace(go.Scattermap(
                lat=ms["lat"], lon=ms["lon"], mode="markers",
                # points dé-clusterisés assez gros/opaques pour rester visibles à FORT zoom
                marker=dict(size=13 if sport == PRIORITY_SPORT else 10,
                            color=SPORT_COLORS[sport], opacity=0.9),
                # maxzoom bas -> les clusters s'ouvrent tôt en points (au lieu de disparaître)
                cluster=dict(enabled=True, color=SPORT_COLORS[sport], size=18,
                             step=12, maxzoom=9, opacity=0.85),
                text=[f"{n} · {sport} · {int(c)} terrains" for n, c in zip(ms["inst_nom"], ms["courts"])],
                hoverinfo="text", name=f"Marché · {sport}"))
    add_clubs_layer(fig)
    fig.update_layout(
        map_style="open-street-map", map_center=center, map_zoom=zoom,
        height=580, margin={"r": 0, "t": 0, "l": 0, "b": 0},
        paper_bgcolor="#050505",
        # légende en bas à gauche -> ne chevauche plus les boutons zoom/pan (en haut à droite)
        legend=dict(bgcolor="rgba(10,10,10,0.75)", font=dict(color="#DDD", size=11),
                    x=0.01, y=0.01, xanchor="left", yanchor="bottom",
                    bordercolor="#1A1A1A", borderwidth=1))
    return fig


def build_folium_map():
    """#8 Vue Folium : marché clusterisé (MarkerCluster) + clubs Anybuddy par-dessus."""
    import folium
    from folium.plugins import MarkerCluster
    m = folium.Map(location=[center["lat"], center["lon"]], zoom_start=int(zoom),
                   tiles="cartodbdark_matter", control_scale=True)
    cap = res_geo.head(4000)            # plafond perf : MarkerCluster reste fluide
    mc = MarkerCluster(name="Marché RES").add_to(m)
    for n, la, lo, sp, c in zip(cap["inst_nom"], cap["lat"], cap["lon"],
                                cap["sport_primary"], cap["courts"]):
        folium.CircleMarker([la, lo], radius=4, color=SPORT_COLORS.get(sp, "#FFF"),
                            weight=1, fill=True, fill_opacity=0.6,
                            popup=f"{n} · {sp} · {int(c)} terrains").add_to(mc)
    for n, la, lo, sp in zip(plotted["name"], plotted["disp_lat"],
                             plotted["disp_lon"], plotted["sport_primary"]):
        folium.CircleMarker([la, lo], radius=7, color=SPORT_COLORS.get(sp, "#FFF"),
                            weight=2, fill=True, fill_opacity=1.0,
                            popup=f"⭐ {n} · {sp}").add_to(m)
    return m, len(cap)


def build_h3_map():
    """#2 Carte hexagonale H3 : couverture marché RES vs clubs Anybuddy par cellule."""
    cells = geo.h3_white_zones(res_f, clubs_f)
    cells = cells[cells["res_installations"] > 0].copy()
    if not len(cells):
        return None, cells
    gj = geo.h3_geojson(cells)
    fig = go.Figure(go.Choroplethmap(
        geojson=gj, locations=cells["h3"], z=cells["coverage_pct"],
        colorscale=[[0.0, "#FF3366"], [0.5, "#FFD600"], [1.0, "#2EE6A8"]],
        zmin=0, zmax=100, marker=dict(opacity=0.5, line=dict(width=0)),
        colorbar=dict(title=dict(text="Couv. %", font=dict(color="#DDD")), tickfont=dict(color="#DDD")),
        text=[f"{int(ri)} install. · {int(rc)} terrains · {int(ab)} club(s) Anybuddy · {cv}%"
              for ri, rc, ab, cv in zip(cells["res_installations"], cells["res_courts"],
                                        cells["anybuddy"], cells["coverage_pct"])],
        hoverinfo="text", name="Couverture H3"))
    fig.update_layout(map_style="carto-darkmatter", map_center=center, map_zoom=zoom,
                      height=560, margin={"r": 0, "t": 0, "l": 0, "b": 0}, paper_bgcolor="#050505")
    return fig, cells


def build_dept_choropleth():
    """#4 Choroplèthe couverture par département (contours officiels france-geojson)."""
    cov = geo.coverage_by_departement(wz)
    if not len(cov):
        return None
    gj = geo.load_departements_geojson()
    for ft in gj["features"]:
        ft["properties"]["dep_res"] = geo.norm_dep(ft["properties"].get("code"))
    fig = go.Figure(go.Choroplethmap(
        geojson=gj, featureidkey="properties.dep_res",
        locations=cov["dep"], z=cov["coverage_pct"],
        colorscale=[[0.0, "#FF3366"], [0.5, "#FFD600"], [1.0, "#2EE6A8"]],
        zmin=0, zmax=100, marker=dict(opacity=0.6, line=dict(width=0.5, color="#000")),
        colorbar=dict(title=dict(text="Couv. %", font=dict(color="#DDD")), tickfont=dict(color="#DDD")),
        text=[f"Dép. {d} · {c}% communes couvertes · {w} zones blanches"
              for d, c, w in zip(cov["dep"], cov["coverage_pct"], cov["n_white"])],
        hoverinfo="text", name="Couverture dép."))
    fig.update_layout(map_style="carto-darkmatter", map_center={"lat": 46.6, "lon": 2.4},
                      map_zoom=4.4, height=560, margin={"r": 0, "t": 0, "l": 0, "b": 0},
                      paper_bgcolor="#050505")
    return fig


# --------------------------------------------------------------------------
# En-tête + KPIs orientés couverture
# --------------------------------------------------------------------------
st.markdown("<h1 style='font-size:2.4rem;font-weight:400;letter-spacing:-0.05em;margin-bottom:0;'>Carte d'acquisition</h1>", unsafe_allow_html=True)
st.markdown(f"<p style='color:#666;font-size:1rem;font-weight:300;margin-bottom:0.8rem;'>Marché total vs présence Anybuddy — {territory_label}.</p>", unsafe_allow_html=True)

if cop:
    bits = []
    if cop["sports"]:
        bits.append(" / ".join(cop["sports"]))
    if cop["lieu"]:
        bits.append(f"près de {cop['lieu']} ({cop['dep'] or '?'})")
    if cop["sans_resa_en_ligne"]:
        bits.append("sans résa en ligne")
    src = "Mistral" if cop["used_llm"] else "mots-clés — ajoute MISTRAL_API_KEY pour l'IA"
    st.info(f"🤖 Copilote [{src}] — compris : **{' · '.join(bits) or 'aucun filtre détecté'}**"
            + ("  ·  *« sans résa » s'applique à tes clubs Anybuddy*" if cop["sans_resa_en_ligne"] else ""))

market_inst = len(res_f)
market_courts = int(res_f["courts"].sum())
located = len(plotted)
hot = int((clubs_f["tier"] == "Hot").sum())
coverage = (located / market_inst * 100) if market_inst else 0
white = int(wz["white_zone"].sum())

st.markdown(f"""
    <div class="kpi-container">
        <div class="custom-kpi"><span class="kpi-title">Installations marché</span><span class="kpi-number">{market_inst:,}</span></div>
        <div class="custom-kpi"><span class="kpi-title">Terrains marché</span><span class="kpi-number">{market_courts:,}</span></div>
        <div class="custom-kpi"><span class="kpi-title">Clubs localisés</span><span class="kpi-number">{located}</span></div>
        <div class="custom-kpi accent"><span class="kpi-title">Clubs Hot 🔥</span><span class="kpi-number" style="color:#FF3366;">{hot}</span></div>
        <div class="custom-kpi"><span class="kpi-title">Taux de couverture</span><span class="kpi-number">{coverage:.1f}%</span></div>
        <div class="custom-kpi"><span class="kpi-title">Zones blanches</span><span class="kpi-number">{white:,}</span></div>
    </div>
""".replace(",", " "), unsafe_allow_html=True)

# Légende sports (chips)
chips = "".join(
    f"<span class='legend-chip'><span class='legend-dot' style='background:{SPORT_COLORS[s]}'></span>{s}</span>"
    for s in ANYBUDDY_SPORTS if s in sel_sports_eff)
st.markdown(f"<div style='margin:0.4rem 0 0.2rem;'>{chips}</div>", unsafe_allow_html=True)

# --------------------------------------------------------------------------
# Onglets
# --------------------------------------------------------------------------
tab_map, tab_wz, tab_targets, tab_data, tab_import, tab_chat = st.tabs(
    ["🗺️  Carte", "⬜  Zones blanches", "🎯  Top cibles", "🗂️  Données", "📥  Import leads", "💬  Assistant"])

# ---- Onglet Carte ------------------------------------------------------------
with tab_map:
    cset = st.columns([1, 1, 4])
    with cset[0]:
        view = st.radio("Moteur", ["Plotly", "Folium"], horizontal=True, label_visibility="collapsed")
    with cset[1]:
        market_mode = st.radio("Fond marché", ["clusters", "densite"], horizontal=True,
                               label_visibility="collapsed",
                               help="clusters = points regroupés en badges (#1) · densite = heatmap")
    if view == "Folium":
        try:
            from streamlit_folium import st_folium
            fmap, n_shown = build_folium_map()
            st_folium(fmap, use_container_width=True, height=580, returned_objects=[])
            st.caption(f"Vue Folium · {n_shown} points marché clusterisés (MarkerCluster) + clubs Anybuddy.")
        except Exception as e:
            st.warning(f"Vue Folium indisponible ({e}). Bascule sur Plotly.")
            st.plotly_chart(build_plotly_map(market_mode), use_container_width=True,
                            config={"scrollZoom": True, "displaylogo": False})
    else:
        st.plotly_chart(build_plotly_map(market_mode), use_container_width=True,
                        config={"scrollZoom": True, "displaylogo": False})
    st.caption("Les clubs d'une même ville sont **dispersés autour du centre** pour la lisibilité "
               "(plusieurs clubs ≠ un seul point). Précision réelle inchangée : **commune** — aucune "
               "coordonnée inventée n'est stockée ni écrite dans HubSpot.")

# ---- Onglet Zones blanches ---------------------------------------------------
with tab_wz:
    st.markdown("<div class='section-title'>Couverture hexagonale (H3) — marché RES vs Anybuddy</div>", unsafe_allow_html=True)
    st.caption("🟥 rouge = marché présent, **aucun** club Anybuddy (à acquérir) · 🟩 vert = déjà couvert.")
    try:
        h3_fig, cells = build_h3_map()
        if h3_fig is not None:
            st.plotly_chart(h3_fig, use_container_width=True,
                            config={"scrollZoom": True, "displaylogo": False})
            nwz = int(cells["white_zone"].sum())
            st.caption(f"{len(cells)} cellules H3 · **{nwz} cellules en zone blanche** "
                       f"(marché dense, 0 club Anybuddy).")
        else:
            st.info("Pas assez de points géolocalisés pour mailler ce périmètre.")
    except Exception as e:
        st.warning(f"Couche H3 indisponible ({e}).")

    st.markdown("<div class='section-title'>Choroplèthe — taux de couverture par département</div>", unsafe_allow_html=True)
    try:
        dept_fig = build_dept_choropleth()
        if dept_fig is not None:
            st.plotly_chart(dept_fig, use_container_width=True, config={"displaylogo": False})
            st.caption("Contours officiels © france-geojson (ODbL). Couverture = % de communes du "
                       "département où Anybuddy est présent.")
        else:
            st.info("Pas de données de couverture pour ce filtre.")
    except Exception as e:
        st.warning(f"Choroplèthe départemental indisponible (contours non téléchargés ?) — {e}")

    st.markdown("<div class='section-title'>Communes en zone blanche (maille fine)</div>", unsafe_allow_html=True)
    wz_white = wz[wz["white_zone"]].head(40)
    if len(wz_white):
        show = wz_white[["dep_code", "commune", "res_installations", "res_courts", "coverage_pct"]].copy()
        show.columns = ["Dép.", "Commune", "Installations", "Terrains", "Couv. %"]
        st.dataframe(show, hide_index=True, width="stretch")
    else:
        st.caption("Aucune commune en zone blanche pour ce filtre.")

# ---- Onglet Top cibles -------------------------------------------------------
with tab_targets:
    st.markdown("<div class='section-title'>Top cibles — installations en zone blanche, triées par potentiel</div>", unsafe_allow_html=True)
    if len(targets):
        show = targets[["inst_nom", "commune", "dep_code", "sport_category", "courts", "market_score", "maps"]].copy()
        show.columns = ["Installation", "Commune", "Dép.", "Sport", "Terrains", "Score", "Maps"]
        st.dataframe(show, hide_index=True, width="stretch", column_config={
            "Maps": st.column_config.LinkColumn("Action", display_text="Ouvrir Maps"),
            "Score": st.column_config.ProgressColumn("Score", min_value=0, max_value=56),
        })
        # Handoff explicite : export CSV des cibles (PAS d'écriture HubSpot — CLAUDE.md #1)
        st.download_button("⬇️ Exporter les cibles (CSV)",
                           show.to_csv(index=False).encode("utf-8"),
                           file_name="anybuddy_cibles.csv", mime="text/csv")
    else:
        st.caption("Aucune cible pour ce filtre.")

# ---- Onglet Données ----------------------------------------------------------
with tab_data:
    st.markdown("<div class='section-title'>État de la donnée</div>", unsafe_allow_html=True)
    status_counts = clubs_f["geo_status"].value_counts()
    n_review = int(status_counts.get("review", 0))
    n_unloc = int(status_counts.get("unlocated", 0))
    n_out = int((mes_clubs["scope"] != "anybuddy").sum())
    st.markdown(f"""
    - **{hot}** clubs Hot 🔥 (priorité remplissage) · **{located}** localisés sur la carte
    - **{n_review}** à confirmer (revue humaine)
    - **{n_unloc}** non géolocalisés
    - **{n_out}** hors catalogue Anybuddy
    """)

    review_path = os.path.join(os.path.dirname(__file__), "reports", "clubs_to_review.csv")
    if os.path.exists(review_path):
        try:
            rev = pd.read_csv(review_path)
        except Exception:
            rev = pd.DataFrame()
        if len(rev):
            with st.expander(f"🔎 Revoir les {len(rev)} matchs à confirmer"):
                st.dataframe(rev, hide_index=True, width="stretch")
                st.download_button("⬇️ File de revue (CSV)", rev.to_csv(index=False).encode("utf-8"),
                                   file_name="clubs_to_review.csv", mime="text/csv")

    st.caption("Un club sans localisation fiable n'est jamais épinglé (CLAUDE.md #4) ; il reste "
               "au backlog. La création de clubs dans HubSpot se fait via l'onglet **📥 Import leads** "
               "(aperçu + validation humaine ; dry-run par défaut).")

# ---- Onglet Import leads -----------------------------------------------------
with tab_import:
    st.markdown("<div class='section-title'>Importer un fichier de leads → enrichir → créer dans HubSpot</div>",
                unsafe_allow_html=True)
    st.caption("Dépose un CSV/Excel hétérogène. L'app normalise, enrichit (vraies sources), "
               "te montre un APERÇU, puis crée les fiches HubSpot après ta validation. "
               "Mode **dry-run par défaut** : rien n'est écrit tant que tu ne confirmes pas.")

    up = st.file_uploader("Fichier de leads (CSV ou Excel)", type=["csv", "xlsx", "xls"])
    if up is not None:
        from leads_agents import agent_map_columns, agent_deal_rationale
        from hubspot_write import build_payloads
        sig = f"{up.name}:{getattr(up, 'size', 0)}"
        # Parsing + mapping (+ agent IA #1) fait UNE fois par fichier (cache) -> pas de rappel Mistral à chaque rerun
        if st.session_state.get("import_sig") != sig:
            try:
                raw = lo.read_file(up)
                mapped, mapping_report = lo.map_columns(raw)
                # Agent IA #1 : mapping de secours des colonnes non reconnues par la table de synonymes
                unresolved = [c for c, f in mapping_report.items() if f is None]
                ai_cols = {}
                if unresolved:
                    sample = raw[unresolved].head(3).to_dict("records")
                    ai = agent_map_columns(unresolved, sample)
                    ai_cols = {c: f for c, f in ai.items() if f and c in raw.columns}
                    for c, field in ai_cols.items():
                        mapping_report[c] = field
                        if field not in mapped.columns:
                            mapped[field] = raw[c].values
                recs = [lo.clean_record(r) for r in mapped.to_dict("records")]
                for rec in recs:
                    rec["route"] = lo.route(rec)
                    rec["completeness"] = lo.completeness(rec)
                    rec["tier"] = build_payloads(rec)["tier"]
                    rec["deal_rationale"] = ""
            except Exception as e:
                st.error(f"Lecture impossible : {e}")
                st.stop()
            st.session_state.update(import_sig=sig, import_records=recs,
                                    import_mapping=mapping_report, import_ai_cols=ai_cols)

        records = st.session_state["import_records"]
        mapping_report = st.session_state["import_mapping"]
        ai_cols = st.session_state["import_ai_cols"]

        st.caption("Mapping colonnes : " + ", ".join(
            (f"`{k}`→{v} 🤖IA" if k in ai_cols else (f"`{k}`→{v}" if v else f"`{k}`→(ignorée)"))
            for k, v in mapping_report.items()))

        if st.button("🔎 Enrichir + justifier (agents IA)"):
            key = os.getenv("GOOGLE_PLACES_API_KEY")
            from leads_enrich import build_market_index
            mkt_index = build_market_index(res_df)          # RES national -> nb de terrains si match fiable
            with st.spinner("Enrichissement (BAN, SIRENE, Places, RES, site) + justif deals IA…"):
                out = []
                for r in records:
                    r = enrich_lead(r, places_key=key, market=res_df, market_index=mkt_index)
                    r["completeness"] = lo.completeness(r)     # recalcul après enrichissement
                    r["route"] = lo.route(r)                   # -> passe de « a_enrichir » à « pret » si complété
                    p = build_payloads(r)
                    r["tier"] = p["tier"]
                    # Agent IA #3 : justification stratégique du deal (Hot uniquement), nourrie zones blanches
                    if p["tier"] == "Hot":
                        cdep = insee_to_dep("", r.get("zip", "")) or r.get("dep", "")
                        ctx = commune_market_context(cdep, r.get("city", ""), res_df, mes_clubs)
                        if ctx["white_zone"]:
                            zone = (f"ZONE BLANCHE : {ctx['res_courts']} terrains de marché RES sur la commune "
                                    f"et AUCUN club Anybuddy (cible d'acquisition prioritaire)")
                        elif ctx["res_courts"]:
                            zone = (f"{ctx['res_courts']} terrains de marché RES sur la commune, "
                                    f"{ctx['anybuddy']} club(s) Anybuddy déjà présents")
                        else:
                            zone = ""
                        r["deal_rationale"] = agent_deal_rationale({
                            "courts": r.get("number_of_courts", ""),
                            "booking": r.get("current_booking_system", "") or "Aucun (papier/Excel)",
                            "sport": r.get("sport_category", ""),
                            "score": p["score"], "tier": "Hot", "zone": zone})
                    else:
                        r["deal_rationale"] = ""
                    out.append(r)
                records = out
            st.session_state["import_records"] = records

        df_prev = pd.DataFrame(records)
        df_prev["créer"] = df_prev["route"] != "a_verifier"
        cols = ["créer", "company", "domain", "email", "phone", "sport_category",
                "number_of_courts", "current_booking_system", "city", "tier", "route", "completeness"]
        cols = [c for c in cols if c in df_prev.columns]
        edited = st.data_editor(df_prev[cols], hide_index=True, width="stretch",
                                disabled=[c for c in cols if c != "créer"])

        # Agent IA #3 rendu VISIBLE : justification des deals Hot
        hot_recs = [r for r in records if r.get("tier") == "Hot" and r.get("deal_rationale")]
        if hot_recs:
            st.markdown("**🔥 Justification des deals Hot — agent IA #3 (Mistral)**")
            for r in hot_recs:
                st.markdown(f"- **{r['company']}** — {r['deal_rationale']}")

        c1, c2 = st.columns([1, 2])
        with c1:
            dry = st.toggle("Dry-run (simulation)", value=True,
                            help="ON = aucune écriture ; OFF = création réelle dans HubSpot")
        with c2:
            confirm = False
            if not dry:
                confirm = st.checkbox("✅ Je confirme l'écriture RÉELLE dans HubSpot")

        if st.button("🚀 Valider la sélection", type="primary", disabled=(not dry and not confirm)):
            selected = [records[i] for i in edited.index[edited["créer"]]]
            reports = [create_lead(r, dry_run=dry) for r in selected]
            ok = sum(1 for r in reports if r.get("created") or r.get("would_create", {}).get("company"))
            dup = sum(1 for r in reports if r.get("duplicate"))
            mode = "SIMULATION (rien écrit)" if dry else "ÉCRITURE RÉELLE"
            st.success(f"[{mode}] {len(selected)} leads traités · {ok} à créer/créés · {dup} doublons ignorés.")
            st.dataframe(pd.DataFrame([{
                "club": r["company"], "tier": r["tier"], "doublon": r["duplicate"],
                "company": bool(r.get("created", {}).get("company") or r.get("would_create", {}).get("company")),
                "deal": bool(r.get("created", {}).get("deal") or r.get("would_create", {}).get("deal")),
                "contact": bool(r.get("created", {}).get("contact") or r.get("would_create", {}).get("contact")),
                "erreurs": "; ".join(r.get("errors", [])),
            } for r in reports]), hide_index=True, width="stretch")

# ---- Onglet Assistant (agent conversationnel, lecture seule) -----------------
with tab_chat:
    st.markdown("<div class='section-title'>💬 Assistant d'acquisition</div>", unsafe_allow_html=True)
    st.caption("Pose une question sur le marché, la couverture, les zones blanches ou les cibles. "
               "L'IA **comprend et formule** ; les **chiffres sont calculés par Python** (jamais inventés). "
               "Lecture seule — aucune écriture.")
    st.session_state.setdefault("chat_history", [])
    with_contacts = st.checkbox("🔎 Inclure les contacts des cibles (téléphone/email — plus lent)", value=False)

    for role, msg in st.session_state["chat_history"]:
        with st.chat_message(role):
            st.markdown(msg)

    with st.form("chat_form", clear_on_submit=True):
        cq = st.text_input("Question", label_visibility="collapsed",
                           placeholder="Ex : cibles padel +8 terrains dans le 33 ?")
        sent = st.form_submit_button("Envoyer")
    if sent and cq and cq.strip():
        from assistant import answer
        with st.spinner("L'assistant calcule (Python) puis formule (IA)…"):
            txt, facts, targets = answer(cq, res_df, mes_clubs, with_contacts=with_contacts)
        st.session_state["chat_history"] += [("user", cq), ("assistant", txt)]
        st.session_state["chat_last_facts"] = facts
        st.session_state["chat_last_targets"] = targets
        st.session_state.pop("assist_leads", None)   # nouvelle question -> on repart d'un aperçu vierge
        st.rerun()

    tg = st.session_state.get("chat_last_targets")
    if tg:
        st.markdown("**🎯 Cibles à prospecter**")
        tdf = pd.DataFrame(tg)
        order = [c for c in ["nom", "commune", "dep", "terrains", "phone", "email", "maps"] if c in tdf.columns]
        st.dataframe(tdf[order], hide_index=True, width="stretch", column_config={
            "maps": st.column_config.LinkColumn("Maps", display_text="Ouvrir"),
            "terrains": st.column_config.NumberColumn("Terrains"),
        })

        # --- Bridge CRM : convertir ces cibles en leads HubSpot (même frontière que l'import) ---
        with st.expander("📥 Convertir ces cibles en leads HubSpot (aperçu · dry-run par défaut)"):
            st.caption("Mêmes garde-fous que l'onglet Import : normalisation → (option) enrichissement vraies "
                       "sources → **aperçu** → **Valider**. Écriture via la frontière unique `hubspot_write.py`, "
                       "**dry-run par défaut** (rien n'est écrit tant que tu ne confirmes pas).")
            from assistant import targets_to_leads
            from hubspot_write import build_payloads
            facts_now = st.session_state.get("chat_last_facts") or {}

            cprep = st.columns([1, 2])
            with cprep[0]:
                a_enrich = st.checkbox("Enrichir (BAN/SIRENE/Places/RES)", value=False,
                                       help="Complète adresse/contact/terrains via les vraies sources — plus lent.")
            if st.button("🔧 Préparer les leads (aperçu)"):
                recs = targets_to_leads(tg, sports=facts_now.get("sports"))
                if a_enrich:
                    from leads_enrich import build_market_index
                    mkt = build_market_index(res_df)
                    with st.spinner("Enrichissement (vraies sources)…"):
                        recs = [enrich_lead(r, places_key=os.getenv("GOOGLE_PLACES_API_KEY"),
                                            market=res_df, market_index=mkt) for r in recs]
                for r in recs:
                    r["tier"] = build_payloads(r)["tier"]
                    r["route"] = lo.route(r)
                    r["completeness"] = lo.completeness(r)
                st.session_state["assist_leads"] = recs

            arecs = st.session_state.get("assist_leads")
            if arecs:
                adf = pd.DataFrame(arecs)
                adf["créer"] = adf["route"] != "a_verifier"
                acols = [c for c in ["créer", "company", "city", "sport_category", "number_of_courts",
                                     "phone", "email", "tier", "route", "completeness"] if c in adf.columns]
                aedit = st.data_editor(adf[acols], hide_index=True, width="stretch", key="assist_editor",
                                       disabled=[c for c in acols if c != "créer"])
                ac1, ac2 = st.columns([1, 2])
                with ac1:
                    a_dry = st.toggle("Dry-run (simulation)", value=True, key="assist_dry",
                                      help="ON = aucune écriture ; OFF = création réelle dans HubSpot")
                with ac2:
                    a_confirm = st.checkbox("✅ Je confirme l'écriture RÉELLE dans HubSpot",
                                            key="assist_confirm") if not a_dry else False
                if st.button("🚀 Créer dans HubSpot", type="primary", key="assist_validate",
                             disabled=(not a_dry and not a_confirm)):
                    sel = [arecs[i] for i in aedit.index[aedit["créer"]]]
                    reports = [create_lead(r, dry_run=a_dry) for r in sel]
                    ok = sum(1 for r in reports if r.get("created") or r.get("would_create", {}).get("company"))
                    dup = sum(1 for r in reports if r.get("duplicate"))
                    warns = list(dict.fromkeys(w for r in reports for w in r.get("warnings", [])))
                    mode = "SIMULATION (rien écrit)" if a_dry else "ÉCRITURE RÉELLE"
                    st.success(f"[{mode}] {len(sel)} cibles · {ok} à créer/créés · {dup} doublons ignorés.")
                    if warns:
                        st.warning("Valeurs écartées (hors picklist HubSpot) : " + " ; ".join(warns))

    if st.session_state.get("chat_last_facts"):
        with st.expander("🔎 Chiffres exacts du dernier calcul (Python, non hallucinés)"):
            st.json(st.session_state["chat_last_facts"])
    st.caption("Exemples : « cibles padel +8 terrains dans le 33 » · « couverture tennis à Lyon » · "
               "« combien de zones blanches en squash dans le 69 »")

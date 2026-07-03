# Plan — Géolocaliser les 91 clubs HubSpot (couche « mes clubs »)

> **MàJ (implémenté) :** scope élargi des 4 sports raquette aux **7 sports Anybuddy**
> (Tennis, Padel, Badminton, Squash, Basket, Beach volley, Foot 5) sur décision de Jean —
> plus d'exclusion ; padel reste mis en avant. Les mentions « racket-only / hors scope 35 »
> ci-dessous sont donc remplacées par « 7 sports / 1 club hors catalogue ». Code livré dans
> `anybuddy_sourcing.py`, `pipeline.py`, `app.py`.

> **Statut : IMPLÉMENTÉ** (voir bandeau ci-dessus). Ce document garde la trace du **raisonnement de conception** ; certaines sections ci-dessous décrivent encore le périmètre initial 4 sports / n8n et sont **superseded** par le code livré (7 sports, 100 % Python, sans n8n).
> Principe directeur : **un point manquant vaut mieux qu'un point faux** (CLAUDE.md #4).
> Méthode validée par un panel multi-agents (4 designs → jury contradictoire → synthèse → critique « ship-with-fixes », correctifs intégrés ci-dessous).

Tes 6 contraintes sont toutes respectées :
1. Jointure **dans le cockpit, en mémoire** — **zéro écriture HubSpot** (lecture seule). ✅
2. Match club HubSpot → installation RES par **nom + code postal, exact d'abord, fuzzy ensuite** (seuil proposé §3). Hérite des **coords natives RES**. ✅
3. **BAN en secours uniquement**, pour un club avec adresse mais sans match RES. ✅
4. Sans coords après tout ça → liste **« non géolocalisés »**, jamais inventé. ✅
5. Couche HubSpot **filtrée aux 4 sports raquette** (exclut Beach volley / Basket / Foot 5). ✅
6. Plan **fichier par fichier** ci-dessous (§5). ✅

---

## 1. Cause racine (pourquoi 0 géo aujourd'hui) — 4 défauts, tous en amont

1. **Le template d'import jette les coords.** Le flux n8n Flow2 *géocode bien* (nœud « Enrichir (API Adresse gouv) » → lat/long), mais le nœud final **« Assembler au format CRM » sort 13 colonnes qui droppent `lat`/`long`/`address`/`postcode`** (ne garde que `City`). *(smoking gun, vérifié)*
2. **HubSpot n'a aucune propriété de coordonnée** (audit portail 148717273 : 0 propriété lat/long). Même un bon géocodage n'a nulle part où atterrir.
3. **Les 91 clubs sont entrés HORS du chemin RES** : attributs offre OK (sport 90/91, courts 90/91, booking 90/91) mais **aucune clé RES** ni géo (`address` 0/91, `zip` 0/91, `city` 3/91). Rien ne les relie au RES.
4. **Le géocodeur BAN existant est dangereux tel quel** : il injecte le **nom du club** dans la requête (`q = address || "company city"`). Un nom de club renvoie une rue homonyme dans une autre ville = **faux point d'apparence précise**. → on **corrige** (jamais le nom dans `q`), on ne copie pas.

**Conséquence honnête :** le facteur limitant n'est pas l'algo, c'est **l'absence de géographie côté HubSpot** (88/91 sans ville). Le match est *difficile par nature*.

---

## 2. Le waterfall géo pour UN club (en mémoire, à chaque run)

Ordre strict (CLAUDE.md #2 : *préférer RES natif, BAN secours, jamais inventer*). **Toute coordonnée passe le garde-fou §3.0 avant d'être acceptée.**

| Étape | Condition | Action | `source` / `precision` |
|---|---|---|---|
| **1a. Match RES exact** | `slug(nom)` **+** `cp` égaux à une installation RES | hériter coord native RES | `res_exact` |
| **1b. Match RES fuzzy** | `token_set_ratio ≥ 90` **+ sport d'accord + corroboration géo positive** (§3.3) | hériter coord native RES | `res_fuzzy` |
| **2. RES à confirmer** | candidat plausible mais non confiant | **NON plotté** → file de revue CSV (§3.4) | `review` |
| **3. BAN secours** | pas de match RES **ET** adresse/ville réelle existe | BAN sur l'**adresse** (jamais le nom) ; score ≥ 0,6 + type ∈ (housenumber, street, municipality) | `ban_address` / `ban_commune` |
| **4. FLAG** | rien ci-dessus | **aucune coordonnée** → liste « à localiser » | `unlocated` |

**Règles dures :** BAN jamais appelé avec le nom du club. Ville seule → centroïde commune, **rendu visuellement distinct** (marqueur creux / opacité, tooltip « localisation approximative — commune »), **jamais mélangé aux pins exacts**, **exclu du calcul des zones blanches**. Sous le seuil → FLAG.

---

## 3. Spec de matching RES ↔ HubSpot

### 3.0 Garde-fou coordonnées (NON NÉGOCIABLE) — *correctif critique intégré*
Le nœud n8n parse `long=c[0]; lat=c[1]` (GeoJSON `[lon,lat]`) **mais ODS `geo_point_2d` est conventionnellement `[lat,lon]`** → risque de **transposition silencieuse de TOUS les points** (un club lyonnais finit dans l'Atlantique).
- **On fige l'ordre UNE fois** par un test unitaire sur 3-4 installations RES connues (coords vérifiées à la main) → on **hard-code** l'ordre réel.
- La BBox France (`41 ≤ lat ≤ 51,5` et `-5,5 ≤ lon ≤ 9,7`) sert **uniquement de filtre de rejet**, **jamais à deviner l'ordre** (sinon un point alpin ~`(46, 6.5)` passe dans les deux sens → on choisirait le mauvais). Hors BBox → FLAG, jamais plotté.
- Installation RES **sans coord valide** → ne peut pas satisfaire l'étape 1 → REVIEW/FLAG (jamais « accepté-puis-rien-à-plotter »).

### 3.1 Génération de candidats (blocking)
1. Index **installations racket-RES** construit par `anybuddy_sourcing.py` : clé `slug(inst_nom)|inst_cp`, + lat/long natifs **validés §3.0**, ville, `dep_code`, courts, sports. **Endpoint `/exports/json`** (pas `/records` : cap `offset+limit ≤ 10000` tronquerait le national → fausses zones blanches). **Assertion : `equipements_téléchargés == total_count`** (compte AVANT agrégation — l'index installations est forcément plus petit, c'est normal).
2. Par club HubSpot : (a) hit **exact** `slug(nom)` ; (b) sinon **token-blocking** (drop stopwords `club, tennis, padel, squash, badminton, complexe, centre, sportif, municipal, le, la, de, du`) → installations partageant ≥1 token, plafond ~50 candidats. **Pas de scan flou sur 150k lignes.**

### 3.2 Features de similarité
| Feature | Rôle |
|---|---|
| `name_token_set_ratio` (RapidFuzz, slug désaccentué) | **principal** |
| `sport_agreement` (sport HubSpot ∈ sports installation) | **gate requis** |
| `cp` / `dep` / `city` agreement (si présent) | **corroboration géo** |
| `courts_proximity` (`abs(diff)`) | tie-break faible, **jamais décisif** |

### 3.3 Seuils proposés (ta demande « propose-moi le seuil ») — *correctifs intégrés*

> **Faille tuée :** « pas de ville en conflit » est satisfait par **absence** de donnée (88/91), pas par accord → auto-accept géographiquement aveugle = pin dans la mauvaise ville. **Interdit.**

- **AUTO-ACCEPT (plotté)** si **l'un** de :
  - **(exact)** `slug(nom)` **ET** `cp` identiques à **une seule** installation → c'est le chemin AUTO le plus sûr ; OU
  - **(fuzzy)** `token_set_ratio ≥ 90` **ET** `sport_agreement` **ET** corroboration géo **positive** = `cp` égal **OU** `city` fuzzy-match (**`dep` seul ne suffit PAS** — un département a 50+ « Tennis Club »).
- **`Multi-raquettes`** (d'un côté ou l'autre) = **PAS un gate sport valable** → **REVIEW** sauf clé forte (`cp` exact, ou ≥2 signaux corroborants).
- **Garde unicité :** `slug(nom)` mappant ≥2 installations dans des **dép. différents** → jamais AUTO sans tie-break géo → REVIEW.
- **REVIEW (NON plotté → CSV)** : `ratio ∈ [75, 90)` avec sport OK ; **ou** `ratio ≥ 90` **sans** corroboration géo (**le cas dominant ici**) ; **ou** 2 candidats à < 5 pts.
- **REJECT** : `ratio < 75` ou conflit sport → BAN (si adresse/ville) sinon FLAG.

> **Réalité semaine 1 (honnête) :** comme 88/91 n'ont ni `cp` ni `city`, **l'AUTO sera proche de 0** au départ. **Le vrai chemin jour 1, c'est la file de REVIEW** + le backfill ville (Décision #1). Ce n'est pas un bug du plan, c'est l'état réel de la donnée — surfacé, pas caché.

### 3.4 Boucle humaine (Lusser) — *round-trip complet, correctif intégré*
`IA propose → validation Python (schéma/BBox/seuils) → humain confirme → coord adoptée.`
- **Sortie** : `reports/clubs_to_review.csv` = `company_id, nom_hubspot, sport, top1_res_key, top1_nom, top1_ville, top1_dep, top1_score, top2_…, top3_…,` **`chosen_res_key` (colonne VIDE à remplir)**.
- **Retour** : `scripts/confirm_reviews.py` lit le CSV rempli, **valide que `chosen_res_key` existe**, **re-passe le garde-fou §3.0** sur sa coord, et l'injecte dans le résultat en mémoire / `reports/geo_confirmed.csv` avec `source='res_review_confirmed'`. Sans ce script, la revue est un cul-de-sac.
- **Aucune écriture HubSpot. Jamais de boucle auto.** (CLAUDE.md #1)

### 3.5 Les 35 clubs non-racket
Beach volley 13, basket 13, foot 5 9 = **hors scope** (CLAUDE.md #5). **Non matchés** (faux positifs garantis contre un RES racket), **non géocodés**, **non plottés**. Tag `scope='non_racket'`, comptés dans un **panneau séparé « Hors scope raquette (35) »** — pas dans le backlog « à localiser ». On **n'élargit pas** le RES à tous les sports pour eux (sur-ingénierie).

---

## 4. Où vit la coordonnée — **en mémoire**, jamais HubSpot
HubSpot reste source de vérité en **lecture seule** (CLAUDE.md #1 & #3). Conformément à ta contrainte « en mémoire » :
- Le résultat du waterfall est un **DataFrame en mémoire** (clé `hubspot_company_id`), reconstruit à chaque run (91 lignes = quasi-instantané, le cache disque est inutile pour le MVP).
- Colonnes : `lat, long, source (res_exact|res_fuzzy|res_review_confirmed|ban_address|ban_commune|none), precision (exact|commune|none), matched_res_key, match_score, scope (racket|non_racket), geo_status (plotted|review|unlocated)`.
- **Persistance légère, seulement pour le backlog humain** : `reports/clubs_to_review.csv` et `reports/clubs_unlocated.csv` (pas la géo elle-même).
- La couche carte **lit HubSpot live** + **LEFT-JOIN en mémoire** ce DataFrame. L'attribut offre HubSpot gagne toujours en conflit.

*(Aucune propriété HubSpot, aucun parquet, aucun write-back dans le MVP. Le write-back éventuel = Décision #2, hors app, humain.)*

---

## 5. Plan fichier par fichier

```
Projet Anybuddy/
  anybuddy_sourcing.py   # COUCHE MARCHÉ TOTAL : sourcing RES + index installations
  pipeline.py            # COUCHE MES CLUBS : lecture HubSpot + match + waterfall géo + filtre raquette
  app.py                 # Streamlit : carte 2 couches + KPI + filtres + panneaux backlog
  scripts/
    confirm_reviews.py   # ingestion des matchs confirmés à la main (Lusser)
    audit_portal.py      # (déjà créé — audit read-only)
  reports/               # clubs_to_review.csv, clubs_unlocated.csv (générés)
  requirements.txt       # à remplir
  .env.example           # HUBSPOT_TOKEN=...
```

### `anybuddy_sourcing.py` — couche « marché total » (RES)
*Porte le nœud n8n « Agréger équipements → clubs », corrigé.*
- `fetch_res_racket()` : `GET .../data-es/exports/json?where=equip_aps_nom in ("Tennis","Padel","Badminton","Squash")` (4 sports, national — **déplafonné de « Tennis / Paris »**), rate-limit 1,1 s, retry 3×, **cache** (le marché ne bouge pas à chaque reload). **Assertion `equip_rows == total_count`.**
- `aggregate_installations(rows)` : regroupe par `slug(inst_nom)|inst_cp`, **compte les terrains**, déduit `sport_category` (ou `Multi-raquettes`), capture GPS via **`parse_res_coord` (§3.0)**. *Correctif :* si l'écart de coord intra-clé > 1 km (campus multi-sites) → flag l'installation au lieu de prendre la 1ʳᵉ ligne.
- `build_index()` → liste/df d'installations `{res_key, nom, slug, cp, ville, dep, lat, long, sports, courts}`. **C'est aussi la base map du marché total — plottable immédiatement, zéro géocodage.**
- **Mentions** : « Source : Ministère des Sports — Data ES (RES) ».

### `pipeline.py` — couche « mes clubs » (cœur)
*Porte le mapper Flow2 + le géocodeur « Enrichir » (corrigé) + le matcher.*
- `read_hubspot_companies()` : **lecture seule** companies (`requests` + token `.env`), props `name, sport_category, number_of_courts, current_booking_system, city, address, zip, …`. **Aucune méthode d'écriture dans ce module.**
- `normalize()` : slug/désaccent/stopwords ; normalise sport HubSpot ↔ `equip_aps_nom`.
- `filter_racket(df)` : **garde uniquement Tennis/Padel/Badminton/Squash/Multi-raquettes** ; tag les autres `scope='non_racket'` (Décision : exclus de la carte, comptés à part). **(Contrainte #5)**
- `match_to_res(clubs, res_index)` : candidats (§3.1) → features (§3.2) → seuils (§3.3) → `accept | review | reject`.
- `geocode_ban(query)` : **client BAN uniquement** (`/search?q=&limit=1`), `q`=**adresse** (jamais le nom), gate `score ≥ 0.6` + type ; 1,1 s + retry. *(porte « Enrichir » en retirant l'injection du nom)*.
- `resolve_geo(clubs, res_index)` : orchestre le **waterfall §2** → DataFrame géo en mémoire + écrit `reports/clubs_to_review.csv` & `clubs_unlocated.csv`.
- `compute_white_zones(res_index, matched_clubs)` : densité installations RES − présence Anybuddy matchée (exclut review/unlocated/centroïde) → score zone blanche.
- *(Plus tard)* `fill_score()` : `min(courts,12)*4` + besoin résa + demande sport → Hot/Warm/Cold (réutilise Flow #1, **indépendant du géo** ; pilote couleur/Top-cibles, **pas** la complétude).

### `app.py` — Streamlit (on garde la coque sombre/Plotly)
- Carte 2 couches : **marché total RES** (base) + **mes clubs** (overlay, par sport, taille = courts, padel mis en avant).
- Centroïdes commune = **style distinct** + tooltip « approx. commune ».
- **KPI couverture** : terrains marché, clubs Anybuddy localisés, **taux de couverture %**, zones blanches.
- **Panneaux backlog** : « X à localiser » et « Hors scope raquette (35) » — la donnée manquante est **affichée, jamais faussée**.
- Filtres **sport + territoire** (national → région/ville). Tuiles © OpenStreetMap.

### `requirements.txt`
`streamlit, pandas, plotly, requests, rapidfuzz, python-dotenv` *(pas de pyarrow : in-memory).*

### `.env.example`
`HUBSPOT_TOKEN=pat-eu1-xxxx` *(le `.env` réel n'est jamais commité).*

---

## 6. Couverture attendue (91 clubs) — honnête
| Bucket | Estimation | Pourquoi |
|---|---|---|
| **AUTO localisés** | **~5–15** (proche de 0 jour 1) | corroboration géo requise + 88/91 sans ville/cp → seuls les noms de marque distinctifs hittant 1 seule installation passent |
| **À REVUE (CSV)** | **~20–30 racket** | noms génériques (« Tennis Club Municipal ») multi-communes → l'humain tranche. **La vraie couverture vient d'ici.** |
| **BAN-only** | **~1–3** | seulement 3/91 ont une ville → centroïde, basse précision |
| **FLAG « à localiser »** | **~40–45** | 35 non-racket + clubs racket sans match ni adresse |

La couverture **monte** quand l'humain vide la revue (~30-60 min) et surtout après **backfill ville** (Décision #1).

---

## 7. Phases
**Phase 1 — MVP « la carte se dessine » (~3-4 j)**
1. `anybuddy_sourcing.py` : `/exports` racket + agrégation + `parse_res_coord` + **test unitaire ordre lat/lon** → marché total rendu, zéro géocodage.
2. `pipeline.py` : `read_hubspot` + `normalize` + `filter_racket`.
3. `pipeline.py` : `match_to_res` + `resolve_geo` (seuils §3.3) → DataFrame géo + CSV revue/unlocated.
4. `app.py` : plotte les `res_exact/res_fuzzy`, panneaux « à localiser » + « hors scope », filtres.
*Différé : BAN complet, UI de revue (le CSV suffit), scoring couleur, fix upstream.*

**Phase 2 — Couverture (~1-2 j)** : BAN secours complet ; `confirm_reviews.py` + (option) mini-UI Streamlit ; **backfill ville** des 56 clubs racket → re-résolution.

**Phase 3 — Cure upstream (~1 j, humain, hors app)** : créer propriétés HubSpot lat/long ; corriger le nœud « Assembler » Flow2 (garder lat/long) ; `write_back_coords.py` (aperçu CSV → confirmer → batch upsert). *Seulement si Décision #2 = oui.*

---

## 8. Risques & décisions à confirmer AVANT de coder

**Risques (tous mitigés dans le plan) :** swap lat/lon (§3.0 + test unitaire) · collision de noms (corroboration géo obligatoire + garde unicité) · cap `/records` 10k (→ `/exports`) · noms de marque ≠ `inst_nom` officiel (→ honnêtement `unlocated`) · clé `inst_nom|cp` multi-sites (→ flag si écart > 1 km).

**Décisions pour toi (Jean) :**
1. **Backfill ville des 56 clubs racket ?** C'est **le** levier de couverture (~20 min de saisie, ou extraction depuis contacts/deals). **Go / no-go ?**
2. **Write-back HubSpot (Phase 3) un jour ?** Le cockpit marche **sans** (tout en mémoire). Oui / non / plus tard ?
3. **Niveau AUTO.** Je recommande **corroboration géo positive obligatoire** (peu d'AUTO mais **zéro faux pin**). Plus permissif = plus de pins mais risque de mauvaise ville. **OK pour la version stricte ?**

---
*Source marché : Ministère des Sports — Data ES (RES). Tuiles © OpenStreetMap. App en lecture seule sur HubSpot. Plan validé par revue contradictoire multi-agents.*

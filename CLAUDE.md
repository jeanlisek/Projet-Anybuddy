# CLAUDE.md — Anybuddy · Acquisition Cockpit

## Mission
Anybuddy est une marketplace deux faces de réservation de terrains de sports de raquette (tennis, padel, badminton, squash). Ce projet construit le **cockpit d'acquisition côté offre** : une app web qui lit le CRM HubSpot et fait ressortir **où acquérir de nouveaux clubs pour remplir des créneaux vides**.

- **North Star = taux de remplissage / d'occupation** (yield), PAS le volume de clubs signés.
- Le CRM ne couvre QUE l'offre (clubs / lieux B2B), **jamais les joueurs**.
- Idée maîtresse : superposer **le marché total** (tous les terrains du RES / data.gouv) et **les clubs déjà chez Anybuddy** (HubSpot). L'écart = les **zones blanches** = la carte d'acquisition.

## Ce qu'on construit (et ce qu'on garde)
Point de départ : le repo existant d'un collègue (app **Streamlit « ANYBUDDY OS »**, fond noir, Plotly). **On garde la coque (le design), on change le moteur.**

Cible :
- Carte de France interactive, **7 sports colorés** (padel mis en avant), **taille du point = nombre de terrains**.
- **Couche zones blanches** : marché total (RES) vs clubs HubSpot → l'écart visible d'un coup d'œil.
- KPIs orientés couverture : terrains du marché, clubs Anybuddy, **taux de couverture %**, zones blanches.
- **Top cibles** : clubs en zone blanche, triés par potentiel de remplissage, avec lien Google Maps.
- Filtres : territoire (national → région / ville), sport, couche.
- (Optionnel) copilote langage naturel : « padel sans résa en ligne près de Lyon ? ».

## Principes non négociables (à respecter partout dans le code)
1. **App en lecture seule sur HubSpot.** L'app ne crée / modifie / supprime AUCUNE donnée HubSpot automatiquement. Toute écriture éventuelle passe par une **action explicite confirmée par un humain** (aperçu + bouton), jamais une boucle auto. *(Loi de Lusser : une chaîne d'étapes IA non vérifiées s'effondre en fiabilité.)*
2. **Géocodage = BAN** (`https://api-adresse.data.gouv.fr/search/?q=...&limit=1`), **jamais Nominatim**. Et **d'abord** utiliser les **coordonnées natives du RES** quand elles existent — ne re-géocode pas ce qui a déjà des coords.
3. **HubSpot = source de vérité.** Un seul système écrit la donnée ; l'app lit.
4. **Un seul schéma cible** pour toute la donnée (voir Schémas).
5. **Multi-sport** : périmètre = les **7 sports du catalogue Anybuddy** — Tennis, Padel, Badminton, Squash, Basket, Beach volley, Foot 5 *(décision du 2026-06-30 : étend les 4 sports raquette d'origine, **aucune exclusion**)*. **Padel = segment prioritaire**, mis en avant sur la carte (couleur + taille). *NB granularité RES : Foot 5 et Beach volley ne sont pas isolés (libellés groupés football/futsal et volley/beach) — à raffiner si besoin.*

## Architecture (flux de données dans cette app)
- **Couche « mes clubs »** : Python lit l'API HubSpot (companies + propriétés) en **déterministe** (`requests` + token Private App). Pas de LLM pour aller chercher la donnée.
- **Couche « marché total »** : sourcing RES (dataset `data-es`, Opendatasoft v2.1), filtré sur les 7 sports Anybuddy, coords natives RES. Pagination + rate-limit ~1,1 s + retry.
- **Géocodage** : uniquement pour les fiches sans coords → BAN.
- **Zones blanches** = agrégation géographique (grille / maille) où densité RES élevée ET présence Anybuddy faible ou nulle.
- **Scoring remplissage** (déterministe, formule fixe) : capacité (nb terrains, plafonné) + besoin (pas de résa en ligne = besoin max) + sport forte demande (padel). → Hot / Warm / Cold. C'est CE score qui pilote la couleur / le halo et le Top cibles — **pas la complétude des données**.
- **Copilote** (`copilote.py`) : **Mistral en API directe** (PAS de MCP), en **lecture seule**. Le LLM ne sert qu'au langage : il *propose* des filtres en JSON → validés par Python (Lusser) → appliqués aux DataFrames déjà lus. Jamais d'écriture, jamais de lecture HubSpot via le LLM. Repli déterministe par mots-clés si pas de clé.

Forme Lusser : `Mistral (propose) → validation Python (schéma / valeurs) → humain confirme (UI) → Python écrit`. Pour le cockpit, il n'y a aucune écriture → la boîte « Write » n'existe pas pour l'agent.

## Le repo existant — fichiers et quoi changer
- `app.py` (Streamlit) : **garder** le design (thème sombre, KPIs, structure). **Remplacer** la logique : supprimer le hack « GPS présent → Hot » ; brancher la lecture HubSpot ; ajouter la couche zones blanches ; KPIs orientés couverture ; filtres sport / territoire ; couleur par sport.
- `pipeline.py` : **supprimer le géocodage Nominatim**. Coords natives RES, BAN en secours. Réintégrer le vrai scoring remplissage.
- `anybuddy_sourcing.py` : **étendu de « Tennis » aux 7 sports Anybuddy** (filtre `aps_name in (...)` sur les libellés RES réels — voir `ANYBUDDY_SPORTS`). National + filtre territoire.
- **Réconcilier** `pipeline.py` et `anybuddy_sourcing.py` : un seul chemin de sourcing (préférer coords natives RES, pas de double géocodage).
- `requirements.txt` : **vide aujourd'hui → à remplir** (streamlit, pandas, plotly OU folium / pydeck, requests). L'app ne démarre pas sans ça.

## Schémas
**CRM HubSpot (ce qu'on lit) — companies :** `name`, adresse / cp / ville, `anybuddy_latitude` / `anybuddy_longitude` (si présents), `sport_category` (1..n des 7 sports), `number_of_courts`, `current_booking_system`, métriques de remplissage si présentes.

**RES (`data-es`) :** `inst_nom`, `inst_adresse`, `inst_cp`, `inst_com_nom`, `dep_code`, `equip_aps_nom`, `coordonnees` (lat / lon natifs). 1 ligne = 1 équipement → **agréger par installation**, compter les terrains.

## Contraintes & conventions techniques
- **Secrets** : token HubSpot et clés via `.env` / `st.secrets`, **jamais en dur**, jamais commité. Fournir un `.env.example`.
- **Pas d'écriture HubSpot** depuis l'app, sauf derrière une action confirmée par un humain.
- **RES** : pagination + rate-limit ~1,1 s + retry 3×. **Cache** les résultats (le marché ne change pas à chaque rechargement).
- **Carte** : Plotly (déjà en place) ou Folium / pydeck si meilleur pour 2 couches. Tuiles © OpenStreetMap. Citer « Source : Ministère des Sports — Data ES (RES) ».
- **Pré-géocodé d'abord** : l'app ne géocode à la volée que ce qui n'a pas de coords.
- Pas de `localStorage` / état navigateur : tout en mémoire / state Streamlit.

## Comment travailler (pour toi, Claude Code)
1. **Lis d'abord** ce fichier + tout le repo existant. Ne code rien avant.
2. **Propose un plan court** : ce que tu changes dans chaque fichier et dans quel ordre. Attends mon OK.
3. Avance **fichier par fichier**, petit pas, teste à chaque étape (`streamlit run app.py`).
4. **N'invente jamais** d'adresse, de coordonnée ou de donnée. Si une donnée manque, signale-le.
5. **Demande avant** toute action destructive ou toute écriture HubSpot.
6. Règle #1 du cours : **ne sur-ingénieurise pas**. Le socle (carte + couche zones blanches + lecture HubSpot) d'abord ; le reste ensuite.

## Definition of Done
- [ ] L'app démarre (`requirements.txt` complet).
- [ ] Lecture HubSpot live (companies) → couche « mes clubs ».
- [ ] Sourcing RES **7 sports**, national, coords natives (BAN en secours).
- [ ] **Couche zones blanches** visible (marché vs Anybuddy).
- [ ] **Scoring remplissage** réel (pas le hack GPS = Hot) → couleur + Top cibles.
- [ ] Padel mis en avant, 7 sports colorés, taille = nb terrains.
- [ ] Filtres sport + territoire.
- [ ] KPI **taux de couverture**.
- [ ] Aucune écriture HubSpot automatique. Sources citées.

## Hors-scope assumé (livrable SANS n8n)
Le cockpit est **100 % Python autonome** ; il n'y a **pas de n8n**. Les flux n8n dans `docs/` ne sont qu'une **référence** (la logique de scoring est portée dans `pipeline.py`). En conséquence, ces fonctions sont **volontairement hors-scope** (cohérent avec un cockpit en lecture seule orienté couverture) :
- ~~**Création / import de clubs dans HubSpot.**~~ **Désormais IN-SCOPE** via l'onglet **📥 Import leads** *(décision du 2026-07-01)* : fichier hétérogène → normalisation (`leads_onboarding.py`) → enrichissement vraies sources (`leads_enrich.py` : BAN/SIRENE/Google Places) + 3 agents IA validés (`leads_agents.py`) → **aperçu** → bouton **Valider**. L'écriture passe par la **frontière UNIQUE `hubspot_write.py`** (CLAUDE.md #3) et UNIQUEMENT après action humaine explicite (CLAUDE.md #1 préservé : aperçu + confirmation, **dry-run par défaut**). Dédup = signaler & ignorer. L'export CSV des cibles reste disponible par ailleurs.
- **Enrichissement / score de complétude au sens « qualité de fiche » comme objectif** : toujours hors-scope **comme North Star** (le North Star reste le **remplissage**). L'enrichissement de l'import sert juste à rendre un lead importable proprement, pas à piloter la priorisation.
- **Routage commercial** (création de deal Hot, upsert Warm, alerte Slack). Le tier Hot/Warm/Cold sert **uniquement** à la priorisation visuelle (couleur/KPI/Top cibles).
- **Géo des clubs HubSpot** : tant que HubSpot n'a ni adresses ni propriété coord, la couche « mes clubs » reste **structurellement faible** (la plupart des clubs tombent au backlog « non géolocalisés »). C'est un **fait de donnée**, pas un bug : aucune coordonnée n'est inventée.

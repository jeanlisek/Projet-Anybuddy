# Anybuddy · Cockpit d'acquisition — le projet de bout en bout

Document de référence complet : ce que fait le projet, comment le code est organisé,
comment marchent les agents IA, et les règles qu'on ne casse jamais.
Pour une version courte, voir [`agents-ia-et-code.md`](agents-ia-et-code.md).

---

## 1. La vision

Anybuddy est une **marketplace de réservation de terrains de sport** (padel, tennis,
badminton, squash, basket, beach volley, foot 5). Deux faces : les **joueurs** qui
réservent, et les **clubs** qui offrent leurs créneaux.

Ce repo ne construit **pas** la marketplace. Il construit un **cockpit interne pour
l'équipe acquisition côté offre** : une web-app qui répond à une seule question —
**« où faut-il aller chercher de nouveaux clubs pour remplir des créneaux vides ? »**

- **North Star = taux de remplissage / d'occupation des créneaux (yield).**
  Pas le nombre de clubs signés. On veut du potentiel de remplissage, pas du volume.
- Le CRM ne couvre **que l'offre** (les clubs / lieux B2B), **jamais les joueurs**.

---

## 2. L'idée maîtresse : les « zones blanches »

On superpose **deux couches** sur une carte de France :

1. **Le marché total** — tous les terrains recensés par l'État
   (dataset public **RES**, Recensement des Équipements Sportifs, data.gouv).
2. **Les clubs déjà clients Anybuddy** — lus dans le CRM **HubSpot**.

**L'écart entre les deux = les zones blanches** : des endroits où il y a un marché
(beaucoup de terrains) mais **aucun club Anybuddy**. C'est la carte de prospection.

```
   marché RES  ─┐
                ├──►  zones blanches = marché présent ET 0 club Anybuddy
   clubs HubSpot┘
```

---

## 3. Les sources de données

| Source | Rôle | Accès |
|---|---|---|
| **RES** (Ministère des Sports, Opendatasoft) | Le marché total : tous les terrains de France, avec coordonnées GPS natives | API publique, cache local |
| **HubSpot** | Nos clubs actuels (companies) : nom, sport, nb terrains, système de résa | API en **lecture seule** (token Private App) |
| **BAN** (Base Adresse Nationale) | Géocoder une adresse **seulement quand les coords manquent** | API publique de l'État |
| **SIRENE / Recherche-entreprises** | Enrichir un lead importé (raison sociale, SIRET) | API publique |
| **Google Places** | Enrichir un lead importé (téléphone, site, email) | API Google |

Règles sur les sources :
- On utilise **d'abord les coordonnées natives du RES** ; on ne re-géocode pas ce qui a déjà des coords.
- Le géocodage se fait **uniquement via la BAN**, jamais Nominatim.
- On cite toujours les sources sur la carte (RES + © OpenStreetMap).

---

## 4. Le flux de données (vue d'ensemble)

```
  ┌─────────────┐     ┌──────────────┐
  │ RES (marché)│     │ HubSpot      │  ← lecture seule
  │ anybuddy_   │     │ (nos clubs)  │
  │ sourcing.py │     │ pipeline.py  │
  └──────┬──────┘     └──────┬───────┘
         │                   │
         │   géoloc manquante ? → geo.py (BAN)
         │                   │
         └────────► pipeline.py ◄─────────┘
                       │
        ┌──────────────┼───────────────┐
        │              │               │
   zones blanches   scoring         Top cibles
   (commune)      (Hot/Warm/Cold)   (à prospecter)
        │              │               │
        └──────────────┼───────────────┘
                       ▼
                    app.py  ── carte, KPIs, 6 onglets
                       ▲
        Copilote / Assistant (IA comprend & rédige ;
                Python calcule et vérifie — loi de Lusser)
```

---

## 5. Le code, module par module

### Cœur / données
- **`app.py`** — l'application Streamlit. Sidebar (filtres territoire + sport + copilote),
  bandeau de KPIs, et 6 onglets (carte, zones blanches, top cibles, données, import, assistant).
  C'est la seule couche « écran ».
- **`anybuddy_sourcing.py`** — récupère **le marché total** dans le RES. Filtre sur les
  7 sports Anybuddy, gère pagination + rate-limit + retry, met en cache (le marché ne change pas
  à chaque rechargement). Garde les **coordonnées natives** du RES.
- **`pipeline.py`** — le moteur métier. Lit HubSpot (companies), croise avec le RES, géolocalise
  les clubs, calcule le **score de remplissage** et les **zones blanches**, et produit le **Top cibles**.
- **`geo.py`** — géocodage BAN pour les adresses **sans coordonnées** uniquement.

### Import de leads (la seule voie d'écriture)
- **`leads_onboarding.py`** — lit un fichier hétérogène (CSV/Excel), devine et normalise les
  colonnes, nettoie les champs, route le lead.
- **`leads_enrich.py`** — enrichit avec de **vraies sources** (BAN, SIRENE, Google Places) :
  adresse, SIRET, téléphone, site, email.
- **`leads_agents.py`** — 3 petits agents IA qui assistent l'import (voir §8).
- **`hubspot_write.py`** — **la frontière UNIQUE d'écriture** vers HubSpot (Company + Deal + Contact).
  **Dry-run par défaut**, dédup, et n'écrit qu'après confirmation humaine explicite.

### IA conversationnelle
- **`copilote.py`** — traduit une phrase en filtres (voir §8).
- **`assistant.py`** — répond aux questions d'acquisition, chiffres calculés par Python.

### Config
- `.env` (tokens, jamais commités) + `.env.example`, `requirements.txt`, dossier `tests/`
  (un fichier de tests par module).

---

## 6. Le scoring de remplissage (déterministe)

Le score décide de la priorité **Hot / Warm / Cold** — c'est lui qui pilote les couleurs,
le halo sur la carte et le Top cibles. **Ce n'est PAS la complétude de la fiche** qui décide,
c'est le potentiel de remplissage. Formule fixe (dans `fill_score`) :

```
score  =  capacité      → min(nb_terrains, 12) × 4        (0 à 48)
       +  besoin de résa → +30 si aucune résa en ligne     (papier/Excel)
                            +12 si concurrent / autre système
                            +4  si Ten'Up / BalleJaune
       +  demande sport  → +8 si Padel, Foot 5 ou Basket   (forte demande)

tier = Hot  si score ≥ 50
       Warm si score ≥ 28
       Cold sinon
```

Logique : **beaucoup de terrains + pas de réservation en ligne = besoin maximal**
(des créneaux vides à remplir), donc priorité haute.

---

## 7. Les zones blanches (logique réelle)

On maille par **(département, commune)** (dans `compute_white_zones`) :

- On agrège le marché RES par commune : nombre d'installations, total de terrains.
- On marque `anybuddy = 1` si la commune a au moins un club Anybuddy géolocalisé
  (robuste aux homonymes et aux arrondissements grâce à la « commune-mère »).
- `coverage_pct` = clubs Anybuddy / installations RES de la commune.
- **`white_zone = vrai`** si la commune a **0 club Anybuddy** ET **≥ 8 terrains** de marché
  (seuil `WZ_MIN_COURTS`, ajustable).

Le **Top cibles** (`top_targets`) prend les installations RES situées en zone blanche,
non encore matchées à un club Anybuddy, et les trie par un score marché
(`min(terrains, 12) × 4 + 8 si sport forte demande`), avec lien Google Maps.

---

## 8. Les agents IA + la loi de Lusser

### Le principe : la loi de Lusser
C'est **l'idée la plus importante du projet**. Une chaîne n'est jamais plus fiable que le
produit de ses maillons : enchaîner des étapes IA sans les vérifier fait **s'effondrer**
la fiabilité. Une IA fiable à 90 % → 5 étapes d'affilée ≈ 59 %, 10 étapes ≈ 35 %.

**Notre réponse** : on ne laisse jamais deux étapes IA se suivre sans contrôle.

```
IA propose  →  Python vérifie  →  (humain confirme si écriture)  →  l'app applique
```

- L'**IA** ne sert qu'à **comprendre / rédiger du texte**.
- Le **code Python** recalcule, valide le format, corrige.
- Toute **écriture** HubSpot passe par une **confirmation humaine** (aperçu + bouton).

Modèle : **Mistral** en appel direct (pas de MCP). Sans clé API, repli **déterministe par
mots-clés** — l'app marche quand même.

### Les 3 briques IA

1. **Le Copilote** (`copilote.py`)
   Comprend une phrase (*« padel sans résa en ligne près de Lyon »*) et la transforme en
   **filtres validés** `{sports, département, lieu, sans_résa}` appliqués à la carte.
   L'IA ne fait que le langage.

2. **L'Assistant** (`assistant.py`)
   Répond aux questions d'acquisition. **L'IA rédige la phrase, mais tous les chiffres sont
   calculés par Python** depuis les vraies données → aucun chiffre inventé. Peut sortir une
   liste de cibles à prospecter (nom, commune, terrains, lien Maps).

3. **Les 3 agents d'import** (`leads_agents.py`)
   - `agent_map_columns` : devine à quoi correspondent les colonnes d'un fichier inconnu.
   - `agent_extract_contact` : extrait téléphone / email d'un texte (revérifié par regex).
   - `agent_deal_rationale` : rédige la justification d'un lead à partir du score déjà calculé.
   Chaque sortie est **revalidée par Python** avant usage.

---

## 9. L'interface

- **Streamlit**, thème **sombre** (`#050505`), police **Plus Jakarta Sans**.
- Carte **Plotly** (option Folium), maillage hexagonal **H3**, choroplèthe départementale.
- **Couleur signature `#FF3366` (rose)** = le **Padel (sport prioritaire)** ET l'état « Hot ».
  Chaque sport a sa couleur (7 sports).
- Sur la carte : **taille du point = nombre de terrains**, **couleur = sport**.

**Sidebar** : logo « ANYBUDDY OS », filtre Territoire (France → département), filtre Sports,
champ Copilote.

**Bandeau de 6 KPI** : Installations marché · Terrains marché · Clubs localisés ·
**Clubs Hot 🔥** · **Taux de couverture %** · Zones blanches.

**6 onglets** :
1. 🗺️ **Carte** — France interactive, points par sport, fond marché (clusters ou densité).
2. ⬜ **Zones blanches** — grille H3 (🟥 à acquérir / 🟩 couvert) + choroplèthe départementale + tableau des communes.
3. 🎯 **Top cibles** — installations en zone blanche triées par potentiel, lien Maps.
4. 🗂️ **Données** — tables brutes.
5. 📥 **Import leads** — upload → normalisation → enrichissement → **aperçu → bouton Valider**.
6. 💬 **Assistant** — copilote conversationnel en lecture seule.

---

## 10. Les règles non négociables

1. **Lecture seule sur HubSpot.** Aucune création / modification / suppression automatique.
   La seule écriture (import leads) passe par une confirmation humaine (aperçu + bouton, dry-run par défaut).
2. **Géocodage = BAN uniquement**, jamais Nominatim, et d'abord les coords natives du RES.
3. **HubSpot = source de vérité.** Un seul système écrit ; l'app lit.
4. **On n'invente jamais** une adresse, une coordonnée, une donnée. Si ça manque, on le signale.
5. **Padel = sport prioritaire**, mis en avant (couleur + taille).
6. **Loi de Lusser partout** : IA propose → Python valide → humain confirme → app applique.
7. On ne sur-ingénieurise pas : le socle (carte + zones blanches + lecture HubSpot) d'abord.

---

## 11. Limites connues (assumées, pas des bugs)

- **Les clubs HubSpot n'ont pas de géoloc aujourd'hui** (adresses / coords absentes).
  Beaucoup tombent donc dans un backlog « non géolocalisés ». C'est un **fait de donnée** :
  on ne fabrique aucune coordonnée. La couche « mes clubs » reste structurellement faible tant
  que HubSpot ne fournit pas d'adresses.
- **Granularité RES** : Foot 5 et Beach volley ne sont pas isolés dans le RES (libellés groupés
  football/futsal et volley/beach) — à raffiner plus tard si besoin.

---

## 12. Glossaire rapide

- **RES** — Recensement des Équipements Sportifs (dataset public de l'État = le marché total).
- **BAN** — Base Adresse Nationale (géocodage officiel).
- **Zone blanche** — commune avec du marché mais 0 club Anybuddy = à prospecter.
- **Tier Hot / Warm / Cold** — niveau de priorité d'un club selon son potentiel de remplissage.
- **Loi de Lusser** — une chaîne d'étapes IA non vérifiées s'effondre en fiabilité → on vérifie chaque étape.
- **North Star** — la métrique qui guide tout : ici le **taux de remplissage des créneaux**.
```

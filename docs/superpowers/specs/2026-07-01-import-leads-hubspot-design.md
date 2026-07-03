# Spec — Sas d'import de leads → enrichissement → écriture HubSpot

- **Date** : 2026-07-01
- **Statut** : validé (design), à implémenter
- **Auteur** : cadrage Claude Code + Jean (validation décisions)
- **Périmètre** : nouvelle fonctionnalité du cockpit Anybuddy (onglet « 📥 Import leads »)

## 1. Contexte & objectif

Aujourd'hui le cockpit **lit** HubSpot (offre/clubs) et fait ressortir les zones blanches. Besoin métier nouveau : un advisor / partenaire / scraping fournit un **fichier de leads hétérogène** (colonnes variables, infos manquantes, jamais au format CRM). Il faut pouvoir le **déposer**, l'**enrichir avec de vraies données**, le **reformater au schéma HubSpot**, le **visualiser/contrôler**, puis **créer les fiches directement dans HubSpot** via un bouton **Valider**.

C'est le portage en Python du **Flow2 n8n « Normaliser & Enrichir »** (référence historique dans `docs/`), **étendu** à l'écriture HubSpot (création Company / Deal / Contact) — fonctionnalité auparavant classée « hors-scope » et **réouverte** ici.

Objectif : protéger la **qualité de la donnée au point d'entrée** (« garbage in, garbage out ») tout en respectant les principes Anybuddy (lecture seule par défaut, écriture uniquement derrière action humaine explicite, jamais de donnée inventée).

## 2. Décisions (issues du cadrage)

| Sujet | Décision |
|---|---|
| Action du bouton Valider | **Écriture API directe** dans HubSpot, derrière aperçu + confirmation humaine (Lusser) |
| Objets créés | **Company** (toujours) · **Deal si Hot** · **Contact** (enrichi) associé |
| Phase du Deal | Toujours **« Qualify Club Fit »** (entrée d'entonnoir) ; tier porté dans **Priorité** (Hot→Haute). Phase modifiable à l'aperçu |
| Sources enrichissement | BAN (adresse/GPS) + API Recherche-entreprises (SIRENE) + **Google Places** + recherche web. **Pas** de finder payant |
| Email | Rempli **seulement** depuis une source fiable, sinon **vide** (jamais deviné) |
| Provider IA | **Mistral** (réutilise la clé/le pattern de `copilote.py`) |
| Répartition IA | **IA ciblée (Lusser)** : déterministe pour le gros, 3 agents Mistral validés par Python |
| Doublons | **Signaler & ignorer** (override ligne par ligne possible) |
| Sécurité écriture | **Dry-run ON par défaut** + double confirmation + read-back |

## 3. Périmètre

**Dans le scope**
- Upload CSV/Excel, mapping colonnes, nettoyage, score, routage, complétude.
- Enrichissement multi-sources avec **provenance** par champ.
- 3 agents IA (mapping secours, extraction contact, justification deal) validés par Python.
- Aperçu interactif éditable + sélection par ligne.
- Écriture HubSpot (Company [+ Deal Hot] [+ Contact]) via une **frontière d'écriture unique**, dry-run par défaut, dédup, read-back.
- Mise à jour CLAUDE.md + `.env.example`.

**Hors scope (pour l'instant)**
- Email-finder payant (Hunter/Dropcontact).
- Création de leads joueurs (le CRM ne couvre que l'offre).
- Routage commercial avancé (Slack, séquences) — on crée le deal, pas plus.
- Mise à jour de fiches existantes (on **ignore** les doublons ; l'upsert pourra venir plus tard).

## 4. Architecture — modules & frontières

Principe : **un seul module écrit** dans HubSpot (CLAUDE.md #3). Tout le reste est pur ou lecture seule.

| Module | Responsabilité | Dépend de | Réseau / IA |
|---|---|---|---|
| `leads_onboarding.py` | `read_file`, `map_columns`, `clean_record`, `completeness`, `route` | pandas, `pipeline.fill_score` | non (sauf appel optionnel agent #1) |
| `leads_enrich.py` | connecteurs vraies données + agrégation provenance | `pipeline.geocode_ban`, requests | BAN/SIRENE/Places/web ; agent #2 |
| `leads_agents.py` | 3 prompts Mistral + validation Python | requests, `copilote` (pattern) | Mistral |
| `hubspot_write.py` | **SEULE écriture** : `search_existing`, `create_company/deal/contact`, `associate`, `read_back` | hubspot SDK / requests | HubSpot (write) |
| `app.py` (onglet) | upload, aperçu éditable, Valider, rapport | les modules ci-dessus, streamlit | — |

### Interfaces clés (contrats)

```python
# leads_onboarding.py
def read_file(uploaded) -> pd.DataFrame                # CSV ou Excel -> lignes brutes
def map_columns(df) -> (pd.DataFrame, dict)            # -> colonnes au schéma cible + rapport mapping
def clean_record(row: dict) -> dict                    # email/tél/domaine normalisés
def completeness(rec: dict) -> int                     # % champs clés remplis
def route(rec: dict) -> str                            # "pret" | "a_enrichir" | "a_verifier"

# leads_enrich.py
def enrich_lead(rec: dict) -> dict                     # ajoute champs + rec["_sources"] = {champ: source}

# leads_agents.py  (chaque fonction = propose -> Python valide)
def agent_map_columns(headers, sample_rows) -> dict    # {colonne_inconnue: champ|None}
def agent_extract_contact(text, club_name, domain) -> dict  # {firstname,lastname,email,phone} validés
def agent_deal_rationale(score_breakdown: dict) -> str # <= 2 phrases, basées sur les chiffres

# hubspot_write.py
def search_existing(domain, name) -> dict | None       # dédup (lecture)
def build_payloads(rec) -> dict                        # company/deal/contact à créer (pur, testable)
def create_lead(rec, dry_run=True) -> dict             # crée + read-back ; dry_run -> simulate
```

## 5. Flux de données

```
Upload (CSV/Excel)
  → read_file
  → map_columns (table synonymes ; agent #1 sur colonnes non résolues)
  → clean_record (email minuscule+désaccent ; tél +33 ; domaine = email > site > slug(nom))
  → fill_score (réutilisé) -> score + tier Hot/Warm/Cold
  → route : pret (complétude 100%) / a_enrichir (récupérable) / a_verifier (ni email ni société)
  → enrich_lead (a_enrichir surtout) : BAN, SIRENE, Places, web ; agent #2 ; provenance tracée
  → APERÇU (table éditable, par ligne : statut, champs, sources, deal+justif, case "créer", dédup)
  → Valider : search_existing (dédup) -> build_payloads -> create_lead(dry_run?)
  → read_back -> rapport (créés / ignorés doublons / erreurs)
```

## 6. Schéma cible & mapping HubSpot

Schéma cible (≈ « 13 colonnes » du Flow2) → propriétés HubSpot :

| Champ cible | Propriété HubSpot | Objet | Normalisation |
|---|---|---|---|
| Company | `name` | company | trim |
| Domain | `domain` | company | email > site web > slug(nom) (clé dédup) |
| Website | `website` | company | http(s) normalisé |
| Phone | `phone` | company | format +33 |
| Sport Category | `sport_category` | company | **rabattu sur les 7 sports Anybuddy** (valeurs exactes lues via get_properties) |
| Number of Courts | `number_of_courts` | company | entier |
| Current Booking System | `current_booking_system` | company | rabattu sur les valeurs HubSpot autorisées |
| City | `city` | company | BAN/Places |
| Address | `address` | company | BAN |
| Postcode | `zip` | company | BAN |
| First name | `firstname` | contact | agent #2 / source réelle |
| Last name | `lastname` | contact | agent #2 / source réelle |
| Email | `email` | contact | source fiable sinon vide |
| Phone (contact) | `phone` | contact | Places / source réelle |
| Completeness % | (interne, non écrit) | — | indicateur aperçu |

Deal (si Hot) : `dealname` = nom club, `pipeline` = `default`, `dealstage` = `appointmentscheduled` (Qualify Club Fit), `hs_priority` = `high` (Hot) ; note/justification = sortie agent #3. *(Phase modifiable à l'aperçu : liste des 7 phases réelles lues via l'API pipelines.)*

> Implémentation : lire les **valeurs d'options exactes** de `sport_category` et `current_booking_system` via `get_properties` (lecture) pour normaliser sans option parasite.

## 7. Les 3 agents IA (prompts + validation Lusser)

Chaque agent : **Mistral propose → Python valide → l'app applique**. Repli déterministe si pas de clé.

**Agent #1 — Mapping de secours**
- Entrée : en-têtes du fichier + 3 lignes d'échantillon, pour les **colonnes non résolues** par la table de synonymes.
- Sortie : `{colonne: champ_cible | null}`.
- Validation : tout champ hors liste autorisée est rejeté ; null accepté.

**Agent #2 — Extraction contact**
- Entrée : **texte réel récupéré** (Place Details, page contact du site, fiche SIRENE, snippets web), + nom du club + domaine.
- Sortie : `{firstname, lastname, email, phone}`.
- Consigne stricte : *« n'extrais QUE ce qui est présent dans le texte fourni ; sinon null ; n'invente jamais »*.
- Validation : `email` doit matcher une regex **ET** apparaître littéralement dans le texte source ; `phone` format FR ; sinon le champ est vidé. Chaque champ retenu porte sa source.

**Agent #3 — Justification du deal**
- Entrée : décompte du score (`number_of_courts`, `current_booking_system`, sport, points, tier).
- Sortie : rationale ≤ 2 phrases, en français.
- Validation : longueur bornée ; doit s'appuyer sur les éléments fournis (best-effort : pas de chiffre absent du décompte).

## 8. Enrichissement & provenance

- **BAN** (`api-adresse.data.gouv.fr`) : adresse/CP/ville/GPS. Réutilise `pipeline.geocode_ban` (cache, gate score, jamais le nom).
- **API Recherche-entreprises** (`recherche-entreprises.api.gouv.fr`, gratuit) : raison sociale, SIREN, parfois dirigeant.
- **Google Places** (Place Details) : téléphone, site web, horaires. Clé `GOOGLE_PLACES_API_KEY` ; **si absente → étape ignorée** (dégradé propre).
- **Recherche web** : récupère du texte réel (site/contact) passé à l'agent #2.
- **Provenance** : `rec["_sources"][champ] = "BAN"|"SIRENE"|"Places"|"web"|"IA-extrait(<source>)"`. Affichée dans l'aperçu. Aucun champ sans source n'est inventé.

## 9. Aperçu (cœur Lusser)

Table éditable, une ligne par lead :
- `statut` : Prêt / Enrichi / À vérifier / **Doublon (déjà dans HubSpot)**
- champs Company (éditables)
- champs Contact + **source de chaque info**
- Deal : tier, phase (déroulant 7 phases), priorité, **justification** (agent #3)
- **case « créer »** (cochée par défaut sauf doublon / à vérifier)
- compteurs en tête (n prêts, n enrichis, n doublons, n à vérifier)
- bouton **« Valider la sélection »**.

## 10. Garde-fous écriture

- `hubspot_write.py` = **unique** point d'écriture (aucune autre fonction n'écrit).
- **Dry-run ON par défaut** : simule tout (dédup + payloads) sans écrire ; affiche le rapport « ce qui SERAIT créé ».
- Passage en écriture réelle : toggle explicite **« je confirme l'écriture réelle »** + bouton (double confirmation).
- **Dédup obligatoire** avant chaque create (`search_existing` par domaine + nom fuzzy) → doublon = ignoré (override possible).
- **Read-back** : après création, refetch l'id pour confirmer ; consigné au rapport.
- **Idempotence** : clé = domaine.
- ⚠️ **Prérequis token** : scopes write `crm.objects.companies`, `crm.objects.contacts`, `crm.objects.deals`. Au démarrage, l'app **teste la capacité d'écriture** ; si absente → onglet bloqué en **dry-run / export** avec message clair (pas de plantage). *(La mémoire projet indique un token actuellement à scopes étroits → à élargir côté HubSpot.)*

## 11. Gestion d'erreurs

- Fichier illisible / format inconnu → message clair, pas de crash.
- Source d'enrichissement indisponible (BAN/SIRENE/Places/web) → le champ reste vide avec source « indisponible », jamais bloquant.
- Mistral absent/HS → repli déterministe (agents #1/#3) ou champ vide (agent #2).
- Erreur d'écriture HubSpot (par ligne) → consignée au rapport, les autres lignes continuent ; rien d'inventé.

## 12. Tests

- **Fixture** : le CSV « sale » du doc Flow2 (Padel Attitude / Le Smash / Inconnu SARL).
- Offline (sans réseau) : `map_columns` (synonymes), `clean_record` (email/tél/domaine), `completeness`, `route`, `fill_score` (réutilisé), `build_payloads` (Company/Deal/Contact corrects), validation des 3 agents (entrées mockées : email absent du texte → vidé), `create_lead(dry_run=True)` (requests mockés, **n'écrit rien**).
- Garder vertes les suites existantes (sourcing/pipeline/copilote/geo).

## 13. Impact CLAUDE.md & config

- **CLAUDE.md** — section « Hors-scope assumé » : retirer « Création / import de clubs dans HubSpot » du hors-scope ; documenter la nouvelle frontière d'écriture `hubspot_write.py` (Lusser : aperçu → humain → écrit), principe #1 préservé.
- **`.env.example`** : ajouter `GOOGLE_PLACES_API_KEY=` (optionnel) ; rappeler les scopes write HubSpot requis.
- **requirements.txt** : pas de nouvelle dépendance (hubspot SDK + requests déjà présents).

## 14. Risques & prérequis

1. **Scopes write HubSpot** (bloquant pour l'écriture réelle) — à élargir ; sinon dry-run/export seulement.
2. **Taux de remplissage email** modéré (pas de finder payant) — assumé (anti-invention).
3. **Qualité d'extraction agent #2** — bornée par la validation « doit figurer dans la source ».
4. **Quota Google Places** — clé optionnelle, dégradé si absente.

## 15. Suite

Après validation de ce spec → `writing-plans` pour le plan d'implémentation détaillé (ordre des modules, étapes testables, jalons dry-run avant écriture réelle).

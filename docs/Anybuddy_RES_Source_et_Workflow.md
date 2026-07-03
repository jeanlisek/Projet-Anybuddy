> ⚠️ **RÉFÉRENCE HISTORIQUE — n8n N'EST PAS déployé dans le livrable.** Le cockpit est 100 % Python (`anybuddy_sourcing.py` source RES en direct). Ce flux n8n est conservé pour mémoire ; seule sa logique d'agrégation est portée en Python.

# Anybuddy — Sourcing #1 : Collecte RES (Data ES / data.gouv.fr)

Premier sous-workflow du pipeline de **sourcing** (le « #3 » de notre schéma). Il alimente le haut du funnel avec la base **officielle et exhaustive** des équipements sportifs, puis se branche sur le flow #2 (enrichissement) et l'import HubSpot.

---

## Fiche source (Phase 1)

| Champ | Valeur |
|---|---|
| **Nom** | Data ES — Recensement des Équipements Sportifs (RES) |
| **Éditeur** | Ministère chargé des Sports |
| **URL portail** | `https://equipements.sports.gouv.fr` |
| **Volume** | 330 000+ équipements / 150 000+ installations, ~90 variables |
| **Fraîcheur** | Mise à jour **quotidienne** (déclarations propriétaires, obligation légale L312-2) |
| **Accès** | **API publique Opendatasoft v2.1**, sans authentification — CSV / JSON |
| **Dataset** | `data-es` (agrégation complète : installation + équipement + activité) |
| **Licence** | **Licence Ouverte / Etalab 2.0** (réutilisation libre, **mention de la source obligatoire**) |
| **Contraintes** | Pas de captcha. Cap API : `offset+limit ≤ 10 000` sur l'endpoint *records* (utiliser *exports* ou boucler par département au-delà). Pas de robots.txt bloquant l'API. |
| **Qualité** | Complétude **élevée** sur nom/adresse/GPS/sport/nb équipements ; **nulle** sur contact (email/tél/responsable) et logiciel de résa → à enrichir. |
| **Priorité** | **HAUTE** (la source de référence pour bâtir l'univers des clubs) |

**Données récupérables (exemple de structure) :**
```json
{
  "inst_nom": "Tennis Club Municipal",
  "inst_adresse": "12 rue du Stade",
  "inst_cp": "75012",
  "inst_com_nom": "Paris",
  "dep_code": "75",
  "equip_nom": "Court n°3",
  "equip_aps_nom": "Tennis",
  "coordonnees": { "lat": 48.84, "lon": 2.39 }
}
```
> Chaque ligne = **un équipement** (un court). Un « club » = une **installation** regroupant N équipements → le workflow **agrège et compte les terrains**.

---

## Endpoint utilisé

```
GET https://equipements.sports.gouv.fr/api/explore/v2.1/catalog/datasets/data-es/records
    ?where=equip_aps_nom in ("Tennis","Padel","Badminton","Squash")
    &limit=100
    &offset=<pageCount*100>
    &select=inst_nom,inst_adresse,inst_cp,inst_com_nom,dep_code,equip_nom,equip_aps_nom,coordonnees
```
Réponse : `{ "total_count": N, "results": [ … ] }`.

---

## Le workflow, nœud par nœud (Phase 2)

| Nœud | Type | Configuration / rôle |
|---|---|---|
| Hebdomadaire (lundi 6h) | **Schedule Trigger** | Rafraîchissement automatique. |
| Test manuel | **Manual Trigger** | Exécution à la demande. |
| Filtre sports (ODSQL) | **Set** | Définit `whereClause` (les 4 sports raquette). Un seul endroit à éditer pour cibler. |
| Collecter RES | **HTTP Request** | Appelle l'API ODS. **Pagination** : `offset = pageCount×100`, stop quand une page renvoie < 100. **Rate-limit** : 1,1 s entre appels. **Retry** : 3× / 3 s. Cap à 90 pages (≤ 9 000 lignes, sous le plafond 10 k). |
| Agréger équipements → clubs | **Code (JS)** | Aplatit les pages, **regroupe par installation** (nom+CP), **compte les terrains par sport**, déduit `sport_category` (ou *Multi-raquettes*), GPS, domaine placeholder, **score de complétude**. Lectures défensives (fallbacks de noms de champs). |
| Générer le CSV | **Convert to File** | CSV au format CRM. |
| Uploader | **Google Drive** | `res_clubs_raquettes_<date>.csv`. |
| Slack · Résumé | **Slack** | Nb de clubs extraits + lien + prochaine étape. |
| Sur erreur → #revops-alerts | **Error Trigger + Slack** | Observabilité (stretch). |

### Mapping vers le schéma CRM

| Champ RES | → Champ CRM | Note |
|---|---|---|
| `inst_nom` | **Company** | nom du club |
| `inst_adresse` / `inst_cp` / `inst_com_nom` | Address / Postcode / **City** | adresse |
| `coordonnees` | lat / long | GPS |
| `equip_aps_nom` (agrégé) | **Sport Category** | *Multi-raquettes* si plusieurs |
| nb d'équipements (compté) | **Number of Courts** | cœur de la valeur RES |
| `dep_code` | dep_code | ciblage géo |
| — | Email / Phone / Responsable / Booking system | **vides → à enrichir** (flow #2, Places, manuel) |
| — | Domain | slug placeholder → vrai domaine à l'enrichissement |
| — | Lead Source | « RES (data.gouv.fr) » |

---

## Ce que le RES NE donne PAS (et la suite logique)

Le RES est parfait pour **l'univers + la localisation + le nombre de terrains**, mais **aucune donnée de contact** ni logiciel de résa. D'où l'enchaînement :

```
RES (ce workflow)  →  flow #2 (normaliser + enrichir : adresse/GPS, puis Places/email finder)  →  import HubSpot (dédup Domaine)  →  flow #1 (scoring & routage)
```

Le CSV de sortie est **déjà au format des 13 colonnes** : tu peux le réinjecter tel quel dans le flow #2 ou l'importer directement (les fiches sans contact resteront en « À enrichir »).

---

## Import & test

1. **Importer** : n8n → *Import from File* → `Anybuddy_RES_Collecte_n8n.json`.
2. **Credentials** : Google Drive + Slack (`#revops`, `#revops-alerts`). *(L'API RES ne demande aucune auth.)*
3. **Confirmer les champs (10 s)** — ouvre la console et lance la requête test :
   `https://equipements.sports.gouv.fr/api/explore/v2.1/catalog/datasets/data-es/records?where=equip_aps_nom%20in%20(%22Padel%22)&limit=1`
   Vérifie les noms réels (`inst_nom`, `inst_cp`, `inst_com_nom`, `equip_aps_nom`, `coordonnees`) et ajuste le `select` + le nœud d'agrégation si besoin (fallbacks déjà prévus).
4. **Tester** via *Test manuel* (clic « Test workflow »).
5. **Aller plus loin** :
   - **Tout le national** : remplace l'URL par l'endpoint **exports** (`.../exports/json?where=...`) — pas de cap 10 k, pas de pagination.
   - **Par territoire** : ajoute `and dep_code="69"` (ou autre) au `whereClause`.

---

## Mentions légales

Données sous **Licence Ouverte / Etalab 2.0**. Réutilisation libre, y compris commerciale, **à condition de citer la source** : « Source : Ministère des Sports — Data ES (RES) ». Tuiles cartographiques éventuelles : © OpenStreetMap (ODbL).

---

*Les sources suivantes du sourcing (Playtomic, Overpass/OSM, Google Places, annuaires fédéraux) suivent la même structure : HTTP/API → parsing → mapping vers les 13 colonnes → dédup → enrichissement. Elles peuvent être ajoutées une par une en sous-workflows jumeaux.*

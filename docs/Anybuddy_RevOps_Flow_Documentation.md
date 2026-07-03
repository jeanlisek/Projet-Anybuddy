> ⚠️ **RÉFÉRENCE HISTORIQUE — n8n N'EST PAS déployé dans le livrable.** Seule la **formule de scoring remplissage** de ce flux est portée en Python (`pipeline.py` `fill_score`) ; le routage (deal/upsert/Slack) est hors-scope du cockpit lecture seule.

# Anybuddy — RevOps Flow (n8n)
### Pattern : **Lead Routing & Qualification**
*Nouveau lead club → Enrichir → Scorer → Router → Créer le deal + Alerter Slack*

---

## 1) Pattern choisi & justification

**Le pattern le plus pertinent pour Anybuddy = la qualification + le routage automatique des leads clubs.**

Pourquoi celui-là (et pas un autre) :

- **Le moteur de croissance d'Anybuddy, c'est signer des clubs pour remplir les terrains.** On scrape / importe des leads clubs **en volume** (déjà ~100 dans le CRM). Le goulot d'étranglement RevOps n'est pas la collecte, c'est **le tri** : quel club appeler en premier ?
- Un commercial qui qualifie 100 clubs à la main, c'est du temps volé à la vente. **On automatise le tri, pas la vente.**
- Le scoring est calé sur le **North Star « remplissage »** : on priorise les clubs à fort *potentiel de créneaux vides à remplir* (beaucoup de terrains **+** pas de réservation en ligne **+** sport à forte demande). C'est exactement là qu'Anybuddy crée le plus de valeur.
- Le flow **réutilise le schéma déjà construit** (sport, nombre de terrains, logiciel actuel, pipeline « Qualify Club Fit ») → cohérence totale CRM ↔ automatisation.

> Patterns écartés : *Deal-stage automation* (utile plus tard, mais on n'a pas encore de volume de deals), *Data hygiene/dedup* (déjà traité par les clés Email/Domaine), *Round-robin* (équipe trop petite aujourd'hui).

---

## 2) Architecture — les modules (≥ 3 ✓)

```
                                   ┌────────────────────────────────────────────┐
                                   │      Router par palier  (Switch)            │
                                   │  Hot ≥ 50  |  Warm 28–49  |  Cold < 28       │
                                   └───┬───────────────┬───────────────┬─────────┘
 Webhook ──► Enrichir & Scorer ──►     │ Hot           │ Warm          │ Cold
 (lead club)   (Code JS)               ▼               ▼               ▼
                                 HubSpot Deal     HubSpot Société   No-Op
                                 (Qualify Club     (upsert,         (liste
                                  Fit)             nurture)          nurture)
                                       │
                                       ▼
                                 Slack #sales-clubs 🔥

 ─────────────────────  Observabilité (stretch)  ─────────────────────
 Error Trigger (toute erreur) ──► Slack #revops-alerts ⚠️
```

| # | Module (nœud) | Type | Rôle |
|---|---------------|------|------|
| 1 | **Webhook · Nouveau lead club** | Trigger | Point d'entrée `POST /anybuddy-new-club-lead` (depuis ton scraper, un formulaire, ou un import). |
| 2 | **Enrichir & Scorer** | Code (JS) | Normalise, calcule le **score de potentiel de remplissage**, déduit le **domaine** (clé anti-doublon) et le **palier** Hot/Warm/Cold. |
| 3 | **Router par palier** | Switch | **Logique de routage** : 3 sorties selon `lead_tier`. |
| 4 | **HubSpot · Créer Deal** | HubSpot | Branche **Hot** : crée le deal au stade *Qualify Club Fit* (pipeline `default`). |
| 5 | **Slack · #sales-clubs** | Slack | Branche **Hot** : alerte l'équipe commerciale en temps réel. |
| 6 | **HubSpot · Upsert Société** | HubSpot | Branche **Warm** : crée/maj la société en nurture (dédup sur le domaine). |
| 7 | **Cold · Ignorer** | No-Op | Branche **Cold** : on ne pollue pas le CRM (extensible : liste de nurture). |
| 8 | **Error Trigger** | Trigger | **Stretch** : capte toute erreur d'exécution. |
| 9 | **Slack · #revops-alerts** | Slack | **Stretch** : notifie l'erreur (workflow, nœud, message, lien). |

*(+ 3 Sticky Notes de documentation directement dans le canvas n8n.)*

---

## 3) Qualité — logique de routage & branches conditionnelles

### Le scoring « potentiel de remplissage » (nœud Code)

| Critère | Logique | Points |
|---------|---------|--------|
| **Capacité** | `nb_terrains × 4` (plafonné à 12 terrains) | 0 → 48 |
| **Logiciel actuel** | Aucune résa en ligne (**besoin max**) | **+30** |
| | Concurrent / « Autre » | +12 |
| | Déjà sur Ten'Up / BalleJaune | +4 |
| **Sport** | Forte demande : padel / foot 5 / basket | +8 |

### Les 3 branches (Switch)

| Palier | Seuil | Action | Pourquoi |
|--------|-------|--------|----------|
| 🔥 **Hot** | score ≥ 50 | Deal HubSpot *Qualify Club Fit* + Slack #sales-clubs | Fort potentiel + besoin réel → on attaque tout de suite |
| 🌤️ **Warm** | 28–49 | Société créée en nurture (pas de deal) | Intéressant mais pas prioritaire → on garde au chaud |
| ❄️ **Cold** | < 28 | No-Op (ignoré) | Peu de terrains / déjà bien équipé → on ne sur-sollicite pas |

**Exemple concret :** un centre de padel, 8 terrains, *aucune* résa en ligne →
`min(8,12)×4 = 32` **+30** (aucun) **+8** (padel) = **70 → Hot** → deal créé + Slack. ✅

---

## 4) Stretch — observabilité (Slack)

Le nœud **Error Trigger** se déclenche sur **n'importe quelle erreur** du workflow (HubSpot indisponible, payload mal formé, credential expiré…) et poste dans **#revops-alerts** :
- le nom du workflow,
- le **nœud en échec**,
- le message d'erreur,
- le **lien direct vers l'exécution** pour rejouer/debug.

➡️ **À activer** : `Settings → Error Workflow → Anybuddy · RevOps`. Tu peux aussi pointer *tous* tes workflows RevOps vers ce même workflow pour centraliser les alertes.

---

## Import & configuration (5 min)

1. **Importer** : n8n → *Workflows* → *Import from File* → `Anybuddy_RevOps_Flow_n8n.json`.
2. **Brancher les credentials** :
   - Nœuds **HubSpot** → ta connexion HubSpot (ou OAuth/Private App, scopes `crm.objects.deals` + `crm.objects.companies`).
   - Nœuds **Slack** → ta connexion Slack ; vérifie les canaux `#sales-clubs` et `#revops-alerts` (ou renomme-les).
3. **Activer le webhook** : ouvre le nœud Webhook → copie l'URL de **Production** (active le workflow pour la version live).
4. **Définir l'Error Workflow** : `Settings → Error Workflow → ce workflow` (pour le stretch).
5. **Tester** avec le payload ci-dessous, puis **Activer** le workflow.

### Payload de test (POST sur l'URL du webhook)

```json
{
  "company": "Padel Attitude Nantes",
  "sport_category": "Padel",
  "number_of_courts": 8,
  "current_booking_system": "Aucun (papier/Excel)",
  "city": "Nantes",
  "email": "camille.fournier@padel-attitude-nantes.fr",
  "firstname": "Camille",
  "lastname": "Fournier"
}
```
> Résultat attendu : score **70 → Hot** → deal créé dans HubSpot + message dans #sales-clubs.

```bash
curl -X POST "<URL_DU_WEBHOOK>" \
  -H "Content-Type: application/json" \
  -d '{"company":"Padel Attitude Nantes","sport_category":"Padel","number_of_courts":8,"current_booking_system":"Aucun (papier/Excel)","city":"Nantes","email":"camille.fournier@padel-attitude-nantes.fr","firstname":"Camille","lastname":"Fournier"}'
```

---

*Note : les noms internes (`appointmentscheduled`, pipeline `default`) correspondent à ton CRM HubSpot déjà construit. Adapte les libellés de canaux Slack si besoin.*

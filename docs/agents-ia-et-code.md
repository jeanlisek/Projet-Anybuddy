# Anybuddy · Cockpit d'acquisition — le code & les agents IA (version simple)

## Ce que fait le projet
On construit un **cockpit interne** pour l'équipe qui recrute de nouveaux clubs de sport
sur la marketplace Anybuddy (padel, tennis, badminton, squash, basket, beach volley, foot 5).

L'idée tient en une phrase : on met **deux couches** sur une carte de France.

1. **Le marché total** — tous les terrains recensés par l'État (données publiques RES / data.gouv).
2. **Les clubs déjà clients Anybuddy** — lus dans le CRM **HubSpot**.

Là où il y a du marché **mais aucun club Anybuddy** = une **« zone blanche »** = un endroit où aller prospecter.

> But n°1 = remplir des créneaux vides (taux de remplissage), pas juste signer des clubs.
> L'app **lit** HubSpot, elle n'écrit jamais toute seule.

---

## Le code, fichier par fichier (simple)

| Fichier | À quoi ça sert |
|---|---|
| `app.py` | L'application (Streamlit). Sidebar avec filtres + 6 onglets + carte + KPIs. C'est l'écran. |
| `anybuddy_sourcing.py` | Va chercher **le marché total** dans le RES (terrains de France), avec cache. |
| `pipeline.py` | Le moteur : croise marché ↔ clubs, calcule les **zones blanches** et le **score** (Hot / Warm / Cold). |
| `geo.py` | Trouve les coordonnées GPS des adresses **quand elles manquent** (via l'API officielle BAN). |
| `leads_onboarding.py` | Nettoie un fichier de prospects importé (colonnes, formats). |
| `leads_enrich.py` | Complète les prospects avec de vraies sources (BAN, SIRENE, Google Places). |
| `hubspot_write.py` | **La seule porte d'écriture** vers HubSpot. Toujours en aperçu d'abord, jamais en auto. |

---

## Le principe clé : la loi de Lusser

C'est **l'idée la plus importante du projet**. La loi de Lusser dit qu'une chaîne
n'est jamais plus fiable que le produit de ses maillons : si tu enchaînes plusieurs
étapes IA sans jamais les vérifier, la fiabilité s'effondre.

Exemple : une IA fiable à 90 %, ça a l'air bien. Mais **5 étapes IA d'affilée** sans
contrôle = 0,90 × 0,90 × 0,90 × 0,90 × 0,90 ≈ **59 %**. Une chaîne de 10 étapes tombe à ~35 %.
Plus tu empiles d'étapes IA non vérifiées, plus ça casse.

**Notre réponse** : on ne laisse jamais deux étapes IA se suivre sans contrôle.
On coupe la chaîne avec une vérification déterministe (du code Python) ou une confirmation humaine.

```
IA propose  →  Python vérifie  →  (humain confirme si on écrit)  →  l'app applique
```

- L'**IA** ne sert qu'à **comprendre / rédiger du texte**.
- Le **code Python** recalcule, valide le format, corrige.
- Pour toute **écriture** dans HubSpot, un **humain** confirme (aperçu + bouton).

C'est pour ça que l'app est fiable : le maillon faible (l'IA) est toujours suivi
d'un maillon solide (le code) avant que ça ait un effet.

---

## Les agents IA (3 briques)

**Règle commune à tous** : l'IA ne sert qu'à **comprendre / rédiger du texte**.
Elle ne va **jamais** chercher la donnée elle-même, et elle **n'écrit jamais** dans HubSpot.
C'est la loi de Lusser appliquée : chaque proposition de l'IA passe par un contrôle Python.

```
IA propose  →  Python vérifie  →  l'app applique
```

Si l'IA se trompe, Python la corrige. Sans clé API, l'app bascule sur une version
« mots-clés » et fonctionne quand même.

Modèle utilisé : **Mistral** (appel direct, pas de plugin).

### 1. Le Copilote — `copilote.py`
Tu écris en français normal : *« padel sans résa en ligne près de Lyon »*.
L'IA traduit ça en **filtres** (sport = padel, département = Lyon, etc.) que l'app applique
à la carte. L'IA ne fait que comprendre la phrase.

### 2. L'Assistant — `assistant.py`
Répond à des questions d'acquisition (*« où manque-t-il des clubs de padel ? »*).
Point important : **l'IA écrit la phrase, mais tous les chiffres sont calculés par Python**
à partir des vraies données. Donc pas de chiffre inventé.

### 3. Les 3 agents d'import — `leads_agents.py`
Ils aident quand on importe un fichier de prospects :
- devine à quoi correspondent les colonnes du fichier,
- extrait le téléphone / l'email depuis un texte,
- rédige la justification d'un prospect à partir de son score.

Chaque proposition de l'IA est **revérifiée par Python** avant d'être utilisée.

---

## En une image

```
   Données publiques (marché)          HubSpot (nos clubs)
              │                                │
              └──────────► pipeline.py ◄───────┘
                              │
                     zones blanches + score
                              │
                           app.py  ← carte, KPIs, filtres
                              ▲
              Copilote / Assistant (IA : comprend & rédige,
                        Python calcule et vérifie)
```

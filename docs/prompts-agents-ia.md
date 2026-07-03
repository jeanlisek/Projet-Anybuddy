# Anybuddy · Les agents IA — prompts, rôles & justification

Ce document décrit **chaque agent IA** du cockpit : ce qu'il fait, où va sa sortie, son **prompt exact**,
et **pourquoi chaque bout du prompt est là**. Tous suivent la même règle (loi de Lusser) :

> **L'IA propose → Python valide → l'app applique.** L'IA ne sert qu'au LANGAGE (comprendre / rédiger).
> Elle ne va jamais chercher la donnée elle-même et n'écrit jamais dans HubSpot sans validation humaine.
> Modèle : **Mistral** (`mistral-small-latest`), appel direct. Sans clé API → repli déterministe.

Il y a **5 agents**, regroupés en 2 familles :
- **2 agents conversationnels** (lecture seule, ne touchent pas le CRM) : le **Copilote** et l'**Assistant**.
- **3 agents d'import** (chaîne fichier → HubSpot) : **mapping colonnes**, **extraction contact**, **justification deal**.

---

# Famille 1 — Agents conversationnels (lecture seule)

## Agent 1 · Le Copilote — `copilote.py`

**Ce qu'il fait** : traduit une phrase en français (« padel sans résa près de Lyon ») en **filtres**
appliqués à la carte. **Sortie → filtres UI** (sport + territoire), jamais le CRM.

**Sortie JSON** : `{"sports": [], "dep": null, "lieu": null, "sans_resa_en_ligne": false}`

**Prompt (system)**
```
Tu convertis une question en FILTRES pour un cockpit d'acquisition de clubs de sport (marché français).
Réponds UNIQUEMENT en JSON valide, sans texte autour :
{"sports": [], "dep": null, "lieu": null, "sans_resa_en_ligne": false}.
- sports = sous-ensemble EXACT de : Tennis, Padel, Badminton, Squash, Basket, Beach volley, Foot 5 (sinon []).
- dep = numéro du département français concerné, en texte : "69", "75", "33", "2A", "974".
  Déduis-le d'une VILLE connue citée (Lyon -> "69", Paris -> "75", Bordeaux -> "33"), sinon null.
- lieu = nom de la ville/commune citée telle quelle, sinon null.
- sans_resa_en_ligne = true si l'utilisateur veut des clubs SANS réservation en ligne (papier/Excel, « sans résa »).
N'invente jamais une ville ou un département absent de la question (déduire le dép d'une ville connue
est autorisé ; inventer une ville ne l'est pas).
Exemples :
  « padel sans résa près de Lyon » -> {"sports":["Padel"],"dep":"69","lieu":"Lyon","sans_resa_en_ligne":true}
  « tennis et squash dans le 33 » -> {"sports":["Tennis","Squash"],"dep":"33","lieu":null,"sans_resa_en_ligne":false}
  « montre les zones blanches » -> {"sports":[],"dep":null,"lieu":null,"sans_resa_en_ligne":false}
```

**Pourquoi ce prompt**
- **« Réponds UNIQUEMENT en JSON »** + `response_format=json_object` → parsing déterministe, pas de phrase parasite à nettoyer.
- **`sports` = sous-ensemble EXACT des 7 sports** → les valeurs collent aux filtres et au catalogue Anybuddy ; tout intrus est rejeté côté Python.
- **`dep` déduit de la ville** (ajout récent) → c'était le maillon faible : avant, le copilote ne sortait qu'un `lieu` texte et un aller-retour géo confondait « blanche » avec une commune. Maintenant Lyon → « 69 » directement, sans réseau et sans ambiguïté.
- **`lieu` conservé en plus de `dep`** → sert de libellé lisible à l'écran (« près de Lyon ») et de repli si `dep` est absent.
- **« N'invente jamais une ville/département absent »** → garde-fou anti-hallucination (Lusser) ; déduire un dép d'une ville connue est explicitement autorisé pour éviter la sur-prudence.
- **3 exemples few-shot** → montrent le format attendu, y compris le cas « aucune contrainte » (zones blanches) → dep null.

**Garde-fou Python** : `_validate` ne garde que les 7 sports valides ; `_valid_dep` rejette tout n° de département inexistant (999, « paris », « 20 » qui est la Corse = 2A/2B). Priorité finale : n° tapé explicitement > `dep` du LLM > résolution BAN de la ville.

---

## Agent 2 · L'Assistant — `assistant.py`

**Ce qu'il fait** : répond aux questions d'acquisition dans le chat. Point clé : **l'IA rédige la
phrase, mais tous les chiffres sont calculés par Python** (faits + cibles) → aucun chiffre inventé.
**Sortie → texte affiché**, jamais le CRM.

**Prompt (system)**
```
Tu es l'assistant d'acquisition d'Anybuddy (North Star = REMPLISSAGE des créneaux vides).
Réponds en français en te basant UNIQUEMENT sur les données JSON fournies (faits + cibles).
Mets en avant EN PRIORITÉ les zones blanches et les cibles à fort potentiel, et LISTE les cibles
pertinentes fournies (nom, commune, terrains) sans en tronquer une utile.
N'invente AUCUN chiffre ni club. Reste concis et actionnable. Si une donnée manque, dis-le.
```
Le message `user` contient un JSON : `{"question": ..., "donnees": {faits calculés par Python}}`.

**Pourquoi ce prompt**
- **« UNIQUEMENT sur les données JSON fournies »** → l'IA ne fait que reformuler des faits déjà calculés ; elle n'a aucun accès à la donnée brute → impossible d'halluciner un chiffre.
- **« North Star = REMPLISSAGE »** → oriente la réponse vers l'objectif métier (occupation), pas le volume de clubs.
- **« EN PRIORITÉ les zones blanches et les cibles à fort potentiel »** (ajout récent) → sans ça, l'IA répondait à plat ; on veut qu'elle remonte d'abord ce qui compte pour l'acquisition.
- **« sans en tronquer une utile »** (ajout récent) → l'ancienne consigne « 3-5 phrases » coupait parfois la liste de cibles ; on privilégie l'actionnable.
- **« N'invente AUCUN chiffre ni club »** + **« si une donnée manque, dis-le »** → double garde-fou Lusser : l'IA doit avouer un trou plutôt que le combler.

**Garde-fou Python** : `compute_facts` calcule marché, zones blanches, top cibles depuis les DataFrames réels ; l'IA ne reçoit que le résultat. Sans clé Mistral, `_format_facts` rend la réponse directement.

---

# Famille 2 — Agents d'import (chaîne fichier → HubSpot)

Ces 3 agents assistent l'onglet **📥 Import leads**. Leur sortie alimente la création de fiches
HubSpot, mais **toujours** après validation Python + aperçu + confirmation humaine (dry-run par défaut).

## Agent 3 · Mapping des colonnes — `leads_agents.py : agent_map_columns`

**Ce qu'il fait** : quand un fichier a des colonnes que la table de synonymes ne reconnaît pas, il
**devine à quel champ CRM** chaque en-tête correspond. **Sortie → schéma normalisé** (puis Company).

**Prompt (system)**
```
Tu mappes les en-têtes d'un fichier de prospects (clubs de sport) vers un schéma CRM.
Pour CHAQUE en-tête fourni, choisis le champ cible le plus probable en t'appuyant sur le nom
de l'en-tête ET sur les valeurs d'exemple (sample_rows) — ex. une colonne remplie d'emails -> email,
de nombres -> number_of_courts.
Réponds en JSON PLAT {"<entete>": "<champ>"|null}, une entrée par en-tête, sans imbrication.
Champs autorisés UNIQUEMENT : company, domain, website, phone, sport_category, number_of_courts,
current_booking_system, city, address, zip, firstname, lastname, email, _contact_name.
Signification des champs — company = nom du club / de l'établissement ; domain = domaine web seul (ex: club.fr) ;
website = URL complète du site ; phone = numéro de téléphone ; email = adresse email de contact ;
sport_category = sport(s) pratiqué(s) (tennis, padel, badminton, squash, basket, beach volley, foot 5) ;
number_of_courts = nombre de terrains / courts / pistes ; current_booking_system = logiciel ou plateforme de réservation ;
city = ville / commune ; address = adresse postale (rue) ; zip = code postal ;
firstname = prénom du contact ; lastname = nom du contact ;
_contact_name = nom complet du gérant / responsable (prénom + nom à scinder).
Chaque en-tête va vers AU PLUS un champ ; si aucun ne correspond, mets null.
N'invente aucun champ hors de cette liste.
Exemple — entrée headers=["Nom du club","Tel","Discipline","Ref interne"],
sample_rows=[{"Nom du club":"Padel Time","Tel":"0612...","Discipline":"padel","Ref interne":"X7"}]
-> {"Nom du club":"company","Tel":"phone","Discipline":"sport_category","Ref interne":null}.
```

**Pourquoi ce prompt**
- **« JSON PLAT … sans imbrication »** → un modèle renvoyait parfois `{"col":{"field":"x"}}` ou `{"mapping":{...}}`, ce qui plantait la validation. On force explicitement la forme plate (et Python déballe quand même en secours).
- **« Champs autorisés UNIQUEMENT : … »** → le mapping doit atterrir sur le **schéma cible exact** (donc sur les propriétés HubSpot après conversion) ; aucun champ inventé.
- **Glossaire d'1 ligne par champ** (ajout récent) → sans ça, le modèle devinait sur le seul nom du champ (`domain` vs `website` ?). Décrire chaque champ rend le mapping bien plus fiable — c'est le prompt où le wording compte le plus.
- **« en t'appuyant sur … les valeurs d'exemple (sample_rows) »** → une colonne d'emails part vers `email` même si l'en-tête est cryptique.
- **« AU PLUS un champ … sinon null »** → évite les doublons et laisse une colonne inconnue de côté plutôt que de la forcer.
- **1 exemple few-shot complet** → montre le format ET le cas « colonne sans correspondance » (`Ref interne` → null).

**Garde-fou Python** : `_validate_mapping` ne garde que les champs du schéma, déballe les formes imbriquées et ne plante jamais sur une sortie inattendue.

## Agent 4 · Extraction du contact — `leads_agents.py : agent_extract_contact`

**Ce qu'il fait** : depuis le **texte réel du site** du club (téléchargé par Python, jamais « browsé »
par l'IA), il extrait le contact. **Sortie → propriétés Contact** (firstname/lastname/email/phone).

**Prompt (system)**
```
Extrait les coordonnées du gérant/contact d'un club depuis le TEXTE fourni.
Réponds en JSON {"firstname","lastname","email","phone"}.
Préfère une PERSONNE nommée (gérant, directeur, responsable) à une boîte générique
(contact@, info@) : mets alors firstname/lastname de cette personne.
RÈGLE ABSOLUE : n'extrais QUE ce qui est présent littéralement dans le texte.
Si une info est absente, mets une chaîne vide. N'invente JAMAIS d'email ni de téléphone.
```

**Pourquoi ce prompt**
- **« depuis le TEXTE fourni »** → l'IA ne va pas sur le web ; c'est Python qui a téléchargé les pages. L'IA ne fait que lire un texte déjà en main (Lusser).
- **« Préfère une PERSONNE nommée … »** (ajout récent) → pour un CRM, un nom de gérant vaut mieux qu'une boîte `contact@` anonyme.
- **« RÈGLE ABSOLUE : … QUE ce qui est présent littéralement »** + **« N'invente JAMAIS »** → anti-hallucination fort, car un email/téléphone faux pollue directement le CRM.

**Garde-fou Python** : `_validate_contact` **rejette** tout email/téléphone qui ne figure pas réellement dans le texte source (l'IA ne peut donc pas glisser une valeur inventée). Repli sans clé : extraction par regex sur le HTML réel.

## Agent 5 · Justification du deal — `leads_agents.py : agent_deal_rationale`

**Ce qu'il fait** : pour un club **Hot**, rédige 1-2 phrases expliquant pourquoi c'est une cible
prioritaire. **Sortie → propriété `description` du deal** HubSpot (persistée, plus seulement affichée).

**Prompt (system)**
```
Rédige en 1 à 2 phrases la justification stratégique du potentiel d'un club pour Anybuddy
(dont le North Star est le REMPLISSAGE des créneaux). Appuie-toi UNIQUEMENT sur les données fournies :
terrains, logiciel de résa, sport, score, ET le contexte de couverture (zone blanche = marché présent
mais peu/pas de clubs Anybuddy = cible d'acquisition prioritaire).
Réponds en JSON {"rationale": "..."}. N'ajoute aucun chiffre absent des données.
```

**Pourquoi ce prompt**
- **« UNIQUEMENT sur les données fournies : terrains, logiciel, sport, score, zone blanche »** → l'IA reformule un raisonnement dont tous les ingrédients sont déjà calculés par Python (le score de remplissage, le contexte zone blanche).
- **« North Star = REMPLISSAGE »** + **explication « zone blanche = … »** → la justification parle le langage métier (couverture / créneaux à remplir), pas la complétude de fiche.
- **« N'ajoute aucun chiffre absent des données »** → empêche l'IA d'inventer un terrain ou un score.

**Garde-fou Python** : si l'IA ne répond pas (pas de clé / erreur), `_rationale_fallback` compose la phrase à partir des mêmes chiffres. La sortie est tronquée à une longueur sûre avant écriture.

---

## En résumé — le fil rouge (Lusser)

| Agent | Sortie va vers | Garde-fou Python |
|---|---|---|
| Copilote | Filtres carte | sports validés, `_valid_dep`, priorité n° tapé |
| Assistant | Texte du chat | chiffres calculés par Python, pas par l'IA |
| Mapping colonnes | Schéma CRM (Company) | `_validate_mapping` (schéma + déballage) |
| Extraction contact | Contact HubSpot | `_validate_contact` (email/tél doivent être dans le texte) |
| Justification deal | `description` du deal | repli déterministe + troncature |

Aucun agent n'écrit dans HubSpot : l'écriture passe par la frontière unique `hubspot_write.py`,
qui **valide en plus les valeurs contre les listes déroulantes réelles du CRM** avant tout appel.
```

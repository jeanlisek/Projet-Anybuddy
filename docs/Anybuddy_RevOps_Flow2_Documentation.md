> ⚠️ **RÉFÉRENCE HISTORIQUE — n8n N'EST PAS déployé dans le livrable.** Le cockpit est 100 % Python et **lit** HubSpot (il n'importe pas, n'enrichit pas, ne dédoublonne pas). Ce flux est conservé pour mémoire uniquement.

# Anybuddy — Normaliser & Enrichir un fichier de leads (n8n)
### Pattern : **Data Onboarding** — la *porte d'entrée qualité* du CRM
*Fichier hétérogène reçu → Mapping → Nettoyage → Score → Routage → Enrichissement → CSV prêt à importer + Slack*

---

## 1) Pattern & justification

**Le problème :** Anybuddy reçoit des listes de leads de partout — un fichier d'une connaissance, un export partenaire, une liste d'événement, du scraping. **Jamais au bon format**, et **toujours avec des trous**. Importer ça brut dans HubSpot = options parasites, doublons, clés de dédup manquantes → **CRM pollué** → **agent Dust (J2) inexploitable** (« garbage in, garbage out »).

**La solution :** un **sas de normalisation**. N'importe quel fichier entre → il ressort **au format exact de ton CRM**, **nettoyé**, **enrichi**, **dédupliquable**, **prêt à importer**. C'est l'automatisation qui **protège la qualité de la donnée au point d'entrée** — et elle **réutilise directement** le template et les clés (Email / Domaine) qu'on a définis.

---

## 2) Les modules (14 nœuds fonctionnels)

| # | Nœud | Type | Rôle |
|---|------|------|------|
| 1 | Réception fichier | **Form Trigger** | Dépose un CSV/Excel (formulaire n8n). *Alternative : trigger Google Drive sur un dossier `/leads-inbox`.* |
| 2 | Lire le fichier | **Spreadsheet File** | Parse le CSV **ou** l'Excel en lignes. |
| 3 | Mapper + nettoyer + scorer | **Code (JS)** | Cœur du flow (voir §3). |
| 4 | Router par complétude | **Switch** | 3 sorties : Prêt / À enrichir / À vérifier. |
| 5 | Enrichir | **Code (JS + API Adresse)** | Complète adresse/CP/ville/**GPS** via `api-adresse.data.gouv.fr` (gratuit, sans clé). |
| 6 | Recombiner | **Merge** | Réunit « prêt » + « enrichi ». |
| 7 | Assembler au format CRM | **Code (JS)** | Sort les **13 colonnes** du template + `Completeness %`. |
| 8 | Générer le CSV | **Convert to File** | Produit le CSV. |
| 9 | Uploader | **Google Drive** | Dépose `leads_crm_ready_<date>.csv`. |
| 10 | Résumé import | **Slack** | Nb de lignes prêtes + lien + rappel dédup. |
| 11 | Compiler fiches à vérifier | **Code (JS)** | Regroupe les fiches inexploitables en 1 message. |
| 12 | Fiches à compléter | **Slack** | Liste les fiches à saisir à la main. |
| 13 | Sur erreur | **Error Trigger** | Stretch (voir §4). |
| 14 | #revops-alerts | **Slack** | Stretch. |

---

## 3) Qualité — le mapping intelligent, le nettoyage, le routage

**Mapping par synonymes (nœud 3)** — peu importe le nom des colonnes du fichier reçu, elles sont rabattues sur le schéma CRM :
- `nom / club / raison sociale / établissement` → **Company**
- `mail / e-mail / courriel` → **Email**
- `tel / téléphone / portable / mobile` → **Phone**
- `terrains / nb terrains / courts / pistes` → **Number of Courts**
- `sport / discipline / activité` → **Sport Category** (rabattu sur les 8 valeurs autorisées)
- `logiciel / outil de résa / plateforme` → **Current Booking System** (rabattu sur les 6 valeurs autorisées)
- … (+ contact/responsable scindé en prénom/nom)

**Nettoyage automatique :**
- Email → minuscules + **accents retirés avant le @** (règle de clé HubSpot).
- Téléphone → format **+33**.
- **Domaine** déduit (clé anti-doublon) : email > site web > slug du nom.
- Sport & logiciel **normalisés sur les valeurs exactes** des listes HubSpot (zéro option parasite).

**Score de complétude** = % des champs clés remplis (company, email, domain, phone, city, sport, terrains).

**Routage (Switch) :**
| Sortie | Condition | Action |
|--------|-----------|--------|
| **Prêt** | complétude 100 % | direct vers l'assemblage |
| **À enrichir** | < 100 % mais récupérable | API Adresse gouv → re-score → assemblage |
| **À vérifier** | ni email ni société | Slack pour saisie manuelle (pas importé) |

---

## 4) Stretch — observabilité (Slack)

**Error Trigger** capte toute erreur (fichier illisible, API Adresse indisponible, credential Google/Slack expiré) et poste dans **#revops-alerts** : nœud fautif + message + lien d'exécution.
➡️ Active : `Settings → Error Workflow → ce workflow`.

---

## Import & configuration

1. **Importer** : n8n → *Import from File* → `Anybuddy_RevOps_Flow2_Normaliser_Enrichir_n8n.json`.
2. **Credentials** : Google Drive (dossier de sortie) + Slack (`#revops`, `#revops-alerts`).
3. **Vérifs rapides** :
   - Nœud *Lire le fichier* : la propriété binaire est `fichier` (= le champ du formulaire). Si tu utilises un trigger Drive, adapte ce nom.
   - Si ta version n8n n'expose pas `this.helpers.httpRequest` dans le nœud Code *Enrichir*, remplace-le par un nœud **HTTP Request** (GET `https://api-adresse.data.gouv.fr/search/?q=...&limit=1`) suivi d'un petit Code de fusion.
4. **Activer** puis ouvrir l'URL du formulaire (nœud Form Trigger) pour déposer un fichier.

### Test
Crée un CSV volontairement « sale » :

```csv
Nom du club;Responsable;Mail;Tel;Discipline;Nb terrains;Ville
Padel Attitude;Camille Fournier;Camille.Fournier@PADEL-ATTITUDE.FR;06 12 34 56 78;padel;6;Nantes
Le Smash;;contact@lesmash.fr;01.23.45.67.89;tennis;;Lyon
Inconnu SARL;Jean;;;;;
```
Résultat attendu : ligne 1 **Prête**, ligne 2 **enrichie** (GPS/CP via API Adresse), ligne 3 **à vérifier** (Slack). Le CSV de sortie a les 13 colonnes du CRM, email en minuscules sans accent, tél en +33, domaine déduit.

---

*Réutilise le même schéma cible et les mêmes clés (Email/Domaine) que le template d'enrichissement et que le flow de qualification — c'est volontaire : un seul format pour tout le pipeline.*

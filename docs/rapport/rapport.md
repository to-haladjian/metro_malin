# Rapport de conduite de projet Data & ML : Métro Malin

*Assistant métro parisien : prévision d'affluence, itinéraires tenant compte des perturbations, agent LLM.*

> Source unique du rapport, convertie vers le modèle Word en fin de projet :
> `pandoc rapport.md -o rapport.docx --reference-doc="../../../Template+de+rapport+de+conduite+de+projet (1).docx"`.
> Les sections 1 et 2 sont rédigées en phase 0 ; les autres seront complétées au fil des phases.

---

## 1. Contexte et analyse des besoins

### 1.1 Présentation

**Organisation (fictive).** Le commanditaire est l'équipe produit d'une application d'information voyageurs en Île-de-France : environ 8 personnes (un product owner, des développeurs mobile et back-end, un designer), sans data scientist dédié. L'application propose déjà un calcul d'itinéraire et affiche les messages de perturbation du réseau.

**Enjeux stratégiques liés à la donnée.**
- **Se différencier** : la plupart des calculateurs optimisent le temps de trajet ; recommander un trajet *moins bondé* et *robuste aux perturbations* apporte une valeur visible pour l'utilisateur.
- **Valoriser l'open data** : Île-de-France Mobilités publie les validations par station depuis 2015, le GTFS et une API temps réel (PRIM), sans coût de licence.
- **Fidéliser aux heures de pointe**, quand la frustration est la plus forte.

**Maturité data & ML.**

| Forces | Faiblesses |
|---|---|
| Équipe produit habituée aux API (déjà consommatrices de PRIM et du GTFS) | Aucun historique des perturbations conservé : les messages sont affichés puis perdus |
| Données ouvertes riches et documentées | Pas de compétence ML interne, ni de suivi d'expériences ou de modèles en production |
| Infrastructure cloud légère existante | Budget nul pour ce prototype : uniquement des offres gratuites |

### 1.2 Collecte et analyse du besoin métier

**Parties prenantes.**

| Partie prenante | Rôle | Attente principale |
|---|---|---|
| Product owner | Commanditaire, arbitre le périmètre | Une fonctionnalité démontrable et mesurable |
| Voyageurs pendulaires | Utilisateurs finaux | Arriver à l'heure, éviter les quais bondés lors d'une perturbation |
| Voyageurs occasionnels ou touristes | Utilisateurs finaux | Une recommandation simple, expliquée en langage naturel |
| Développeurs de l'application | Intégrateurs | Une API documentée, stable et testée |
| Juridique / DPO | Conformité | Respect des licences (ODbL), du RGPD et de l'AI Act |
| Fournisseurs de données (IDFM / PRIM, Open-Meteo) | Sources | Respect des quotas et des conditions d'utilisation |
| Data scientist (moi) | Conception et réalisation | Des données suffisantes et un protocole d'évaluation honnête |

**Méthode de recueil.**
1. **Documentation** des sources ouvertes (fiches IDFM, documentation PRIM) et vérification automatisée de leur disponibilité (`make check-sources`, voir `docs/sources.md`).
2. **Analyse fonctionnelle** des calculateurs d'itinéraire existants : critères proposés, affichage de l'affluence, traitement des perturbations. *Relevé à finaliser (grille en annexe).*
3. **Entretiens courts** avec 3 à 5 usagers du métro, avec une grille de 5 questions (trajet habituel, réaction à une perturbation, tolérance à un détour pour éviter la foule, confiance dans un assistant conversationnel). *À mener ; synthèse à intégrer.*

**Besoins identifiés et hiérarchisation (MoSCoW).**

| # | Besoin | Priorité | Justification |
|---|---|---|---|
| B1 | Proposer un itinéraire alternatif quand une ligne est perturbée | **Must** | Cœur de la valeur ; dépend du graphe et des perturbations en direct |
| B2 | Prévoir l'affluence d'une station pour un jour et une heure donnés | **Must** | Différenciation ; données historiques disponibles |
| B3 | Arbitrer entre temps et affluence selon la tolérance de l'usager | **Must** | Modèle de décision explicite (paramètre λ) |
| B4 | Expliquer la recommandation en langage naturel | **Should** | Confiance et accessibilité ; c'est le rôle de l'agent |
| B5 | Répondre à des questions sur l'historique (« la station X est-elle plus chargée le lundi ? ») | **Could** | Faible coût une fois l'outil SQL en place |
| B6 | Itinéraires accessibles (PMR) | **Won't (cette version)** | Données d'accessibilité à étudier ; listé en perspective |
| B7 | RER, Transilien, bus | **Won't (cette version)** | Hors périmètre du PoC ; le graphe le permettra plus tard |

Matrice impact / effort : B1 et B3 ont un fort impact pour un effort moyen et sont prioritaires. B2 a un fort impact pour un effort élevé (modélisation). B4 a un impact moyen pour un effort moyen. B5 a un impact faible pour un effort faible.

**Contraintes.**
- **Métier** : une recommandation doit rester plausible (pas de détour absurde) et dire honnêtement quand la donnée manque.
- **Opérationnelles** :
  - offres gratuites uniquement (hébergement, LLM, base de données, CI) ;
  - quotas PRIM et quotas LLM ;
  - données de validation publiées avec plusieurs mois de décalage.
- **Données** : les validations comptent des *entrées* en station, pas les sorties, les correspondances ni la fraude ; c'est un indicateur d'affluence, pas une mesure de charge à bord.
- **Réglementaires** :
  - *Licences* : ODbL pour les validations, avec attribution IDFM et partage à l'identique de toute base dérivée publiée ; licence du GTFS à confirmer.
  - *RGPD* : les données sources sont agrégées, donc non personnelles. En revanche, les questions posées à l'agent peuvent révéler des habitudes de déplacement : pas de compte utilisateur, journaux minimisés et à durée de conservation limitée.
  - *AI Act* : un assistant conversationnel relève des obligations de transparence. L'utilisateur doit savoir qu'il échange avec une IA.

---

## 2. Audit de la solution data existante

### 2.1 Solution actuelle

Aujourd'hui, l'application :
1. calcule des itinéraires à partir du GTFS en minimisant le temps de trajet ;
2. interroge PRIM à la demande et affiche les messages de perturbation tels quels ;
3. ne conserve aucune donnée : ni historique des perturbations, ni journal des recherches.

```mermaid
flowchart LR
    GTFS[GTFS IDFM] --> CALC[Calcul d'itinéraire<br/>temps minimal]
    PRIM[API PRIM<br/>info trafic] --> AFF[Affichage brut<br/>des messages]
    CALC --> APP[Application]
    AFF --> APP
```

### 2.2 Évaluation de l'adéquation aux besoins

| Critère | Constat | Écart |
|---|---|---|
| Pertinence métier | Le calcul ignore l'affluence et ne relie pas les perturbations à l'itinéraire | B1, B2, B3 non couverts |
| Performance | Calcul rapide (graphe de petite taille) | Aucun |
| Historique et apprentissage | Aucune donnée conservée : impossible d'évaluer ou d'améliorer quoi que ce soit | Il faut collecter dès maintenant |
| Explicabilité | Messages bruts, souvent longs, en HTML | B4 non couvert |
| Scalabilité et coût | Faible charge, coût nul | Rester gratuit en ajoutant ML et LLM |
| Qualité et fiabilité | Aucun test automatisé ni suivi de la disponibilité des sources | Il faut des tests, une CI et des alertes |

**Écarts majeurs et premières actions (phase 0).**
1. *Pas d'historique des perturbations* → collecteur PRIM toutes les 15 minutes vers une base Supabase, idempotent, avec un journal des exécutions et une alerte en cas d'échec.
2. *Pas de vérification des sources* → script `check_sources` exécutable à la demande.
3. *Pas d'affluence* → prévision à partir des validations historiques (phase 2).

```mermaid
flowchart LR
    PRIM[API PRIM] -->|toutes les 15 min| CRON[GitHub Actions<br/>collect.yml]
    CRON --> DB[(Supabase<br/>disruptions,<br/>collector_runs)]
    CRON -->|échec| ISSUE[Issue GitHub]
    OD[Open data IDFM<br/>validations, GTFS] --> CHECK[check_sources]
```

---

## 3. Identification d'une solution technique cible
*À rédiger en phase 3 : comparatif (itinéraire temps seul / règles / ML + optimisation + agent), avantages et inconvénients, schéma d'architecture cible, facteurs clés de succès, priorisation des cas d'usage.*

## 4. Appui stratégique et méthodologique
### 4.1 Proposition de démarche projet
*Feuille de route en 8 phases (0 à 7), CRISP-DM, jalons.*
### 4.2 Aide à la prise de décision
*Risques et opportunités, scénarios budgétaires (0 € aujourd'hui vs passage à l'échelle payant), KPI métier et techniques, impacts éthiques et légaux.*

## 5. Contrôle et suivi du projet
### 5.1 Tableau de bord de pilotage
*Délais, livrables, santé du collecteur (`collector_runs`), qualité des données, performances ML.*
### 5.2 Outils et process de suivi
*MLflow, GitHub Projects, CI, Logfire.*

## 6. Conclusion & recommandations
*À rédiger en fin de projet.*

## 7. Annexes
- Dépôt : *lien à ajouter après publication sur GitHub*
- Inventaire des sources : `docs/sources.md`
- Grille d'entretien usagers et relevé des calculateurs existants : *à ajouter*

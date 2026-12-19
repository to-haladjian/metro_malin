# Rapport de conduite de projet Data & ML : Métro Malin

*Assistant métro parisien : prévision d'affluence, itinéraires tenant compte des perturbations, agent LLM.*

> Source unique du rapport, convertie vers le modèle Word en fin de projet :
> `pandoc rapport.md -o rapport.docx --reference-doc="../../../Template+de+rapport+de+conduite+de+projet (1).docx"`.
> **Cadre du projet.** Le commanditaire, ses parties prenantes et leurs besoins sont **fictifs**, et **aucun entretien n'a été mené**. Les besoins sont des hypothèses, tirées de l'analyse documentaire des sources et du fonctionnement des calculateurs d'itinéraire, et de l'analyse des données. Les données, les modèles et leurs résultats sont, eux, réels.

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
2. **Analyse fonctionnelle** du fonctionnement d'un calculateur d'itinéraire classique : critère optimisé, place de l'affluence, traitement des perturbations. Elle fonde les hypothèses de l'audit (§2).
3. **Analyse des données** : effet des grèves, saturation de certaines stations, perturbations collectées. Elle a permis de quantifier les besoins B1 à B3 (§3.2).
4. **Pas d'entretiens.** Le projet étant fictif, aucun usager n'a été interrogé : les besoins ci-dessous sont des hypothèses. En situation réelle, 3 à 5 entretiens courts les valideraient avant tout pilote. Une grille de cinq questions est proposée en annexe.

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

**Écarts majeurs et premières actions.**
1. *Pas d'historique des perturbations* → collecteur PRIM toutes les 15 minutes vers une base Supabase, idempotent, avec un journal des exécutions et une alerte en cas d'échec.
2. *Pas de vérification des sources* → script `check_sources` exécutable à la demande.
3. *Pas d'affluence* → prévision à partir des validations historiques.

```mermaid
flowchart LR
    PRIM[API PRIM] -->|toutes les 15 min| CRON[GitHub Actions<br/>collect.yml]
    CRON --> DB[(Supabase<br/>disruptions,<br/>collector_runs)]
    CRON -->|échec| ISSUE[Issue GitHub]
    OD[Open data IDFM<br/>validations, GTFS] --> CHECK[check_sources]
```

---

## 3. Identification d'une solution technique cible

### 3.1 Méthode d'identification et de priorisation des cas d'usage

Les besoins B1 à B7 (§1.2) ont été évalués selon quatre critères, notés de 1 à 3. Chaque note s'appuie sur une vérification et non sur une intuition :
- **l'impact** pour le voyageur ;
- **la disponibilité des données** : sources testées par `make check-sources`, historique disponible ;
- **la mesurabilité** : peut-on prouver le gain avec un protocole honnête ?
- **l'effort**.

| Cas d'usage | Impact | Données | Mesurable | Effort | Décision |
|---|---|---|---|---|---|
| B1 Itinéraire de repli en cas de perturbation | 3 | 3 (GTFS + collecte PRIM) | 3 (rejeu des perturbations collectées) | 2 | **Prioritaire, réalisé** |
| B3 Arbitrage temps / affluence | 3 | 2 (dépend de B2) | 3 (rejeu, courbe selon λ) | 1 | **Prioritaire, réalisé** |
| B2 Prévision d'affluence | 3 | 3 (validations 2019, 2022 → 2026) | 3 (validation chronologique) | 3 | **Prioritaire, réalisé** |
| B4 Explication en langage naturel | 2 | 3 (les outils du projet) | 2 (évaluation déterministe sur 42 cas) | 2 | **Réalisé** |
| Compréhension du texte des messages | 2 | 2 (corpus collecté, 200 messages annotés) | 3 (jeu de test annoté à la main) | 3 | **Réalisé** : trois approches comparées, extraction branchée sur les itinéraires |
| B5 Questions sur l'historique | 1 | 3 | 2 | 1 | Reporté |
| B6 Accessibilité (PMR), B7 RER et bus | 2 | 1 (données à étudier) | 2 | 3 | Hors périmètre de cette version |

L'ordre de réalisation découle de ces dépendances : collecte d'abord, puisque l'historique des perturbations n'existe pas en open data ; puis données d'affluence, prévision, graphe et rejeu ; enfin l'API, l'assistant et l'interface, qui ne font qu'exposer ce qui précède.

### 3.2 Comparatif des approches

**Pour la décision d'itinéraire (cœur du besoin B1–B3)**

| Approche | Principe | Avantages | Inconvénients | Résultat mesuré |
|---|---|---|---|---|
| A. Existant : temps seul | Plus court chemin sur le GTFS, messages affichés bruts | Simple, rapide | Ignore les perturbations et la foule ; le voyageur découvre la coupure sur place | Sur 374 trajets touchés par 75 perturbations réelles, **40 % des itinéraires habituels sont coupés** [IC 95 % : 29–51 %] |
| B. Règles | Fermer toute ligne citée par un message ; affluence par moyenne du type de jour | Explicable, sans apprentissage | Trop grossier : une ligne entière fermée pour une seule station ; pas d'anticipation | Non retenu : le placement des perturbations sur le tronçon exact est déjà possible grâce aux quais listés par PRIM |
| **C. Retenue : ML + optimisation + agent** | Graphe (station, ligne) ; perturbations placées sur le tronçon exact ; coût = temps + attente + correspondances + λ × exposition prévue ; prévision LightGBM ; assistant qui explique | Évite les impasses ; arbitrage réglable ; chiffres traçables | Plus de composants à maintenir ; dépend de la qualité de la prévision | Évite toutes les impasses évitables. L'itinéraire « moins de foule » réduit l'exposition de **2,9 %** sans minute de plus (λ = 1) et de **6,0 %** pour 0,26 min de plus (λ = 4) |

**Pour la prévision d'affluence (B2)**

| Approche | WAPE, validation (2e semestre 2025) | WAPE, test (1er semestre 2026) |
|---|---|---|
| Moyenne des 4 dernières semaines | 22,8 % | 12,9 % |
| Moyenne par type de jour sur un an | 20,0 % | 13,2 % |
| « Même période l'an dernier » | 17,5 % | **11,7 %** |
| **LightGBM quantile** (retenu) | **13,9 %** | 12,8 % |

Le modèle l'emporte nettement sur la validation, et partout sur les jours particuliers : dimanches et fériés, semaine de Noël, stations récentes. Il perd le pli de test sur les jours ordinaires : la croissance du réseau a ralenti en 2026 (+4 à 6 %, contre +10 % l'année précédente), et le modèle avait appris la croissance passée. Une expérience a montré que cette croissance n'est pas prévisible à 6–12 mois. Le choix s'est fait sur la validation seule, et l'écart est documenté (`docs/forecast.md`).

**Pour l'assistant (B4)**

| Option | Constat |
|---|---|
| Texte libre généré par un LLM | Rejeté : chiffres invérifiables, risque d'invention |
| **Agent à outils et sortie typée** (retenu) | Le modèle ne calcule rien. Il appelle les mêmes fonctions que l'API et rend une réponse structurée, contrôlée par l'évaluation |
| Fournisseur Mistral (prévu) | Son mode gratuit n'inclut plus l'API (HTTP 402, code 2314) : abandonné |
| **Fournisseur Gemini, offre gratuite** (retenu) | 15 requêtes par minute et 500 par jour. Sur 42 cas : **95,2 % de réponses conformes** [IC 95 % : 88,1–100 %], aucun refus à tort |

**Pour la compréhension des messages**

Les champs structurés de PRIM donnent la ligne et parfois des arrêts, mais pas le tronçon touché, la période, la cause ni le bus de remplacement : ces informations ne sont que dans le texte. Trois approches extraient du message les mêmes éléments : segments (tronçon, station, sens, lieu de l'incident, dates, heures), effet de chaque impact, cause, jours, partie de la journée et indicateurs.

| Approche | Principe | Données d'apprentissage | Coût et dépendance |
|---|---|---|---|
| A. Règles | Expressions régulières sur les formulations relevées dans le corpus | Aucune | Aucun ; instantané, déterministe |
| B. CamemBERT affiné | Étiquetage BIO des segments par `almanach/camembert-base` ; effet et choix par TF-IDF et régression logistique | 140 messages annotés (suggestions du LLM corrigées à la main) | Entraînement de 2 min sur GPU gratuit (Colab) ; modèle de 440 Mo à héberger |
| C. LLM (Gemini, offre gratuite) | Extraction en sortie typée, consignes tirées du guide d'annotation | Aucune | Une requête par message ; quota de 500 requêtes par jour |

**Protocole.**
- **Jeu de test** : 60 messages, tirés pour couvrir toutes les familles d'effet, et annotés **à la main uniquement**, sans suggestion. Le découpage se fait par gabarit de message : aucun gabarit n'est à la fois en entraînement et en test.
- **Mesures** :
  - F1 des segments (même étiquette et même texte, après normalisation) ;
  - F1 des **impacts** reconstitués : effet, portée et stations, soit ce que le graphe utilise. Le « placement » est le même F1 sans l'effet ;
  - exactitude de la cause, des jours et de la partie de la journée ; F1 des indicateurs ;
  - intervalles de confiance à 95 % par bootstrap sur les messages, larges avec 60 messages.
- **Commande** : `make eval-nlp`, une exécution MLflow par évaluation.

| Mesure (60 messages) | A. Règles | B. CamemBERT | C. LLM |
|---|---|---|---|
| F1 des segments | 0,77 [0,69–0,85] | 0,85 [0,78–0,92] | **0,89** [0,83–0,93] |
| F1 des impacts | 0,78 [0,68–0,87] | 0,85 [0,77–0,93] | **0,97** [0,92–0,99] |
| F1 du placement (sans l'effet) | 0,79 | 0,90 | **0,97** |
| Exactitude de la cause | 0,82 [0,72–0,92] | 0,67 [0,55–0,78] | **0,97** [0,92–1,00] |
| Jours / partie de la journée | 0,97 / **0,98** | 0,95 / 0,95 | **0,98** / 0,92 |
| F1 des indicateurs (bus de remplacement, affluence…) | **1,00** | 0,33 | 0,67 |
| Latence par message | < 1 ms | non mesurée (inférence dans le notebook) | 4,3 s (médiane), 7,4 s (p95) |

**Lecture des résultats.**
- **Le LLM est nettement le plus juste sur ce qui sert au graphe** : 0,97 de F1 sur les impacts, contre 0,85 et 0,78, avec des intervalles qui ne se recouvrent pas avec ceux des règles. Il est stable d'une exécution à l'autre : trois exécutions sur la même référence donnent 0,97 à 0,98 sur les impacts.
- **Les erreurs restantes du LLM portent surtout sur les bornes de texte.** Il omet souvent le « sur » de « sur toute la ligne » (F1 de 0,39 sur ce segment), ce qui ne change rien à l'impact reconstitué. Il manque aussi certains indicateurs.
- **CamemBERT apprend bien les segments avec seulement 140 exemples** : 0,94 sur les bornes de tronçon, 1,00 sur les dates et heures de fin. Mais ses classifieurs de cause et d'indicateurs, entraînés sur si peu de messages, sont faibles (cause : 0,67).
- **Les règles sont parfaites sur les indicateurs et sur « toute la ligne »**, des formulations très figées. Elles échouent dès que la phrase varie : lieu de l'incident (0,63), station seule (0,67), sens (0,57).
- Aucune approche ne retrouve les bornes du bus de remplacement, présentes dans un seul message de test.

**Choix retenu : le LLM pour l'extraction, les règles en secours.** Chaque message n'est extrait qu'une fois, à sa première collecte : la latence de 4 s ne gêne donc pas, et le quota suffit tant que les nouveaux messages distincts restent sous 500 par jour. Les règles prennent le relais quand le quota est épuisé ou le service indisponible : elles n'ont aucune dépendance et restent sûres sur les formulations figées. CamemBERT n'est pas retenu à ce stade. Il deviendrait intéressant avec davantage de messages annotés, pour se passer d'un service externe.

**Mise en œuvre.** Après chaque collecte, un job distinct extrait les nouveaux messages du métro avec le LLM et stocke le résultat ; ses échecs ne déclenchent pas l'alerte de collecte. Les itinéraires en direct placent chaque perturbation depuis le texte : extraction du LLM si elle existe, sinon les règles. Si le texte ne donne rien de plaçable, les champs structurés de PRIM prennent le relais, si bien que lire le texte ne fait jamais perdre une perturbation. Sur les 1 341 messages distincts du métro collectés, la lecture par les règles place 82 % des messages comme les champs structurés. Les écarts examinés corrigent ces derniers : trois stations non desservies au lieu de tout le tronçon qui les sépare, ou « perturbé sur le reste de la ligne » en plus du tronçon coupé. Sur les 40 messages les plus récents, la lecture par le LLM n'a jamais besoin du repli (`docs/routing.md`).

**Limites.**
- Le jeu de test est petit (60 messages) : les écarts entre approches proches doivent se lire avec les intervalles.
- La référence a été corrigée après une première évaluation. Une relecture de cohérence avec le guide d'annotation a relevé 27 erreurs avérées sur 20 messages : causes, bornes, « de X vers Y » lu comme un sens… Ces corrections sont tracées dans le journal du guide, et les résultats de la première évaluation sont conservés (`reports/nlp_evaluation_before_corrections.json`). Les trois approches y gagnaient : impacts 0,73 → 0,78 pour les règles, 0,87 → 0,97 pour le LLM, dont le prompt avait aussi reçu les règles précisées du guide.
- Le rattachement des noms aux identifiants de station du GTFS n'est mesuré qu'indirectement, par l'accord avec les champs structurés : l'évaluation compare les stations par nom normalisé.
- La période et les plages horaires viennent encore des champs structurés de PRIM ; celles lues dans le texte ne sont pas utilisées.

### 3.3 Architecture cible

```mermaid
flowchart LR
    subgraph Sources ouvertes
        VAL[Validations IDFM]
        GTFS[GTFS IDFM]
        PRIM[API PRIM<br/>info trafic]
        CAL[Calendrier, météo]
    end
    PRIM -->|toutes les 15 min<br/>cron-job.org → GitHub Actions| DB[(Supabase<br/>messages collectés)]
    DB <-->|nouveaux messages du métro| EXT[Extraction par LLM<br/>une fois par message]
    VAL & CAL --> DATA[make data<br/>tables + contrôles qualité]
    GTFS --> GRAPH[make graph<br/>graphe station × ligne]
    DATA --> FC[make forecast<br/>LightGBM P50/P90]
    FC --> BUNDLE[data/serving<br/>tables versionnées]
    GRAPH --> BUNDLE
    FC -.->|métriques, modèles| MLF[(MLflow)]
    BUNDLE --> SVC[services partagés<br/>itinéraire, affluence, perturbations]
    DB --> SVC
    SVC --> API[API FastAPI<br/>image Docker GHCR]
    SVC --> AGENT[Assistant<br/>Gemini + outils]
    SVC --> UI[Interface Streamlit]
    AGENT --> API
    AGENT --> UI
```

**Principes structurants :**
- **Une seule implémentation métier** (`services`) pour l'API, l'interface et l'assistant : les trois affichent les mêmes chiffres.
- **Des tables de service versionnées** (1,4 Mo) : le déploiement ne dépend pas du pipeline de données.
- **Chaque composant fonctionne en mode dégradé** : sans base, pas de perturbations en direct ; sans prévision, itinéraire au temps seul ; sans clé LLM, pas d'assistant. Le reste continue de répondre.

### 3.4 Facteurs clés de succès et points de vigilance

| Facteur clé ou vigilance | Constat dans le projet | Réponse apportée |
|---|---|---|
| **Collecter tôt l'historique des perturbations** | Aucune archive en open data | Collecteur dès le premier jour : 510 exécutions, toutes réussies |
| **Fiabilité de la planification gratuite** | La planification de GitHub Actions n'a lancé qu'une exécution en 24 h | Déclenchement externe gratuit (cron-job.org) : aucun trou de plus de 16 min depuis |
| **Décalage de publication des validations** | Les données s'arrêtent 5 à 12 mois avant la date prévue | Évaluation avec le même décalage ; cible relative à l'an dernier |
| **Qualité des jointures** | Identifiants de station erronés dans les fichiers 2022–2025 | Rattachement par code de station, contrôles bloquants (99,8 % des entrées rattachées) |
| **Volatilité des offres gratuites** | Mistral a retiré l'API de son mode gratuit | Fournisseur LLM paramétrable ; Gemini en place |
| **Non-déterminisme du LLM** | Le modèle a inventé une station de départ malgré une consigne explicite | Garde-fou déterministe dans l'outil d'itinéraire ; évaluation répétée avec intervalles |
| **Erreurs silencieuses** | Des marches du GTFS remplaçaient des trajets en train, et les lignes étaient coupées en morceaux | Contrôle de connexité de chaque ligne ajouté à la construction du graphe |
| **Apprentissage raté sans erreur** | Le premier affinage de CamemBERT a tourné sans erreur, mais sa perte stagnait au-dessus de celle d'un modèle qui ne prédit que la fréquence des étiquettes : il étiquetait toute station comme fin de tronçon | Taux d'apprentissage propre à la couche de classification ; contrôle d'apprentissage dans le notebook avant toute prédiction |
| **Qualité de la référence d'évaluation** | Des erreurs d'annotation pénalisaient à tort les approches | Relecture de cohérence avec le guide, corrections tracées, résultats avant et après conservés |

## 4. Appui stratégique et méthodologique

### 4.1 Proposition de démarche projet

**Méthode : CRISP-DM**, conduit par incréments livrables. Chaque incrément passe par la compréhension, la préparation, la modélisation et l'évaluation, puis est déployé (branche, revue par pull request, intégration continue) avant le suivant.

| Phase CRISP-DM | Réalisation dans le projet |
|---|---|
| Compréhension du métier | Commanditaire, parties prenantes, besoins priorisés (§1) ; audit de l'existant (§2) |
| Compréhension des données | Vérification des sources ; analyse exploratoire (tendance, grèves, JO, hétérogénéité, fermetures) |
| Préparation | Pipeline `make data` reproductible ; contrôles qualité bloquants ; graphe GTFS contrôlé |
| Modélisation | LightGBM quantile ; graphe multicritère ; agent à outils ; extraction des messages (règles, CamemBERT, LLM) |
| Évaluation | Validation chronologique avec références naïves ; rejeu de perturbations réelles ; 42 cas déterministes ; 60 messages annotés à la main ; intervalles bootstrap |
| Déploiement | API et image Docker publiée par la CI ; interface Streamlit ; tables de service versionnées |

**Feuille de route et jalons.**

| Jalon | Contenu | Date | État |
|---|---|---|---|
| J1 Cadrage et collecte | Besoins, sources vérifiées, collecteur en production | 30/11/2026 | ✅ |
| J2 Données d'affluence | Pipeline, contrôles qualité, analyse exploratoire | 30/11/2026 | ✅ |
| J3 Modèles | Graphe et itinéraires, prévision, rejeu, suivi MLflow | 06/12/2026 | ✅ |
| J4 Exposition | API, assistant évalué | 06/12/2026 | ✅ |
| J5 Mise à disposition | Interface, tables de service, image Docker publiée | 07/12/2026 | ✅ |
| J6 Compréhension des messages | Annotation (60 cas de test, 140 d'entraînement), comparaison de trois approches | 19/12/2026 | ✅ |
| J6 bis Intégration | Extraction branchée sur les itinéraires, règles puis champs structurés en secours | 19/12/2026 | ✅ |
| J7 Restitution | Rapport, carte mentale, démonstration | soutenance | ⏳ |

**Responsabilités.**
- **Data scientist (moi)** : conception, réalisation, évaluation et documentation.
- **Product owner (fictif)** : arbitrage du périmètre aux jalons.
- **Mentor** : validation du sujet et revue de la démarche.
- **Annotateur** : moi aussi, avec une règle stricte. Le jeu de test est annoté à la main uniquement, sans suggestion. Il a ensuite été relu pour sa cohérence avec le guide d'annotation, avec un assistant de programmation IA ; chaque correction est tracée dans le journal du guide. Le jeu d'entraînement part de suggestions du LLM, toutes vérifiées et corrigées à la main.

### 4.2 Aide à la prise de décision

**Risques et opportunités.**

| Risque | Probabilité | Impact | Atténuation |
|---|---|---|---|
| Une offre gratuite disparaît (déjà arrivé avec Mistral) | Moyenne | Élevé pour l'assistant | Fournisseur paramétrable ; le reste du service ne dépend pas du LLM |
| Le niveau du réseau dérive (croissance imprévisible) | Élevée | Moyen | L'indice d'affluence est relatif à chaque station, donc une erreur uniforme change peu le choix d'itinéraire. Mise à jour à chaque trimestre publié |
| Sources modifiées (format des fichiers, identifiants) | Moyenne | Élevé | Contrôles bloquants, `check-sources`, alerte du collecteur |
| Usage abusif de l'assistant (quota, coûts) | Moyenne | Moyen | Clé d'API, 10 questions par session, plafond de requêtes par question |
| Le LLM affirme un fait faux | Faible à moyenne | Élevé pour la confiance | Chiffres tirés des outils, garde-fous, évaluation répétée, mention « IA » |

| Opportunité | Valeur |
|---|---|
| Historique des perturbations constitué en continu | Calibrer les effets (ralentissement, durée) et prévoir la durée d'une perturbation |
| Placement des perturbations sur le graphe | Base pour des alertes personnalisées sur les trajets habituels |
| Architecture déjà conteneurisée | Passage au RER et au tramway sans refonte, puisque le GTFS les contient |

**Scénarios budgétaires** (prix officiels relevés le 07/12/2026, hors temps humain) :

| Poste | S0 : preuve de concept (aujourd'hui) | S1 : pilote, 1 000 questions par jour | S2 : production, 10 000 questions par jour |
|---|---|---|---|
| LLM (Gemini 3.1 Flash-Lite) | Offre gratuite, 500 requêtes par jour | ≈ 45 $/mois | ≈ 435 $/mois |
| Base de données (Supabase) | Gratuite, mise en veille possible | Pro : 25 $/mois (sans mise en veille, sauvegardes) | Pro : 25 $/mois et plus selon le volume |
| Hébergement de l'API et de l'interface | Streamlit Community Cloud, gratuit, mis en veille | Conteneur sur un hébergeur managé (à chiffrer) | Plusieurs instances, supervision (à chiffrer) |
| Intégration continue, registre d'images | GitHub, gratuit pour un dépôt public | Idem | Idem |
| **Total hors hébergement** | **0 €** | **≈ 70 $/mois** | **≈ 460 $/mois** |

Hypothèse de coût du LLM, mesurée sur l'évaluation : environ 4 600 jetons en entrée et 200 en sortie par question. Au tarif payant (0,25 $ par million en entrée, 1,50 $ en sortie), cela fait environ 0,0015 $ par question. Le passage au payant a un second avantage : les données envoyées ne servent plus à entraîner les modèles du fournisseur.

**Temps humain récurrent (estimation) :**
- une demi-journée par trimestre pour intégrer les nouvelles validations et réévaluer la prévision ;
- deux à trois jours, une fois, pour l'annotation de la compréhension des messages ;
- une surveillance hebdomadaire de quelques minutes, sur la santé du collecteur et la CI.

**Indicateurs de succès.**

| Type | Indicateur | Valeur actuelle | Cible |
|---|---|---|---|
| Métier | Part des trajets touchés dont l'itinéraire habituel est coupé, et qu'on évite | 40 % des trajets touchés étaient coupés, tous évités | Maintenir 100 % d'évitement |
| Métier | Exposition à la foule évitée (λ = 1) | 2,9 % sans minute de plus | Suivie, à confronter à la satisfaction des voyageurs |
| Métier | Satisfaction et confiance des voyageurs | Non mesurée (projet fictif, pas d'usagers interrogés) | Questionnaire au pilote |
| Technique | WAPE de la prévision par rapport à la meilleure référence | −3,6 pts en validation ; +1,0 pt en test | Battre la référence sur les jours particuliers |
| Technique | Couverture du P90 | 82 % (validation), 94 % (test) | 90 % ± 5 |
| Technique | Réponses conformes de l'assistant | 95,2 % [88,1–100] | ≥ 90 %, aucun refus à tort |
| Technique | Disponibilité du collecteur | 100 % des exécutions réussies, aucun trou de plus de 16 min | ≥ 99 % |
| Technique | Latence | Itinéraire 30 à 100 ms ; assistant 12 s en médiane, lente à cause de l'espacement imposé par l'offre gratuite | Assistant < 5 s en offre payante |

**Impacts à prendre en compte dans les recommandations.**
- **Éthiques.**
  - Orienter les voyageurs vers les lignes calmes peut déplacer la foule, d'où un effet de rétroaction non modélisé. Il faut le mesurer avant tout déploiement large.
  - La prévision s'appuie sur les entrées, pas sur la charge à bord, et l'interface le dit.
  - L'accessibilité (PMR) n'est pas couverte : c'est une perspective prioritaire.
- **Légaux et réglementaires.**
  - **RGPD** : aucun compte utilisateur, et les journaux ne contiennent ni les questions ni les identifiants des voyageurs. Sur l'offre gratuite, en revanche, Google peut utiliser les questions, ce qui est signalé dans l'interface. En production, il faut une offre payante sans réutilisation des données.
  - **AI Act** : l'assistant relève des obligations de transparence. L'interface indique qu'il s'agit d'une IA, et il le confirme si on le lui demande.
  - **Licences** : les tables publiées dérivées des validations le sont sous ODbL, avec l'attribution à Île-de-France Mobilités. La licence PRIM est à confirmer avant de rediffuser le texte des messages.
- **Organisationnels.**
  - Un processus trimestriel de mise à jour des données et du modèle.
  - Un responsable de la surveillance du collecteur.
  - L'annotation comme compétence à maintenir si l'on garde l'approche apprise.

## 5. Contrôle et suivi du projet

### 5.1 Tableau de bord de pilotage

| Domaine | Indicateur | Source | Fréquence |
|---|---|---|---|
| Délais | Jalons atteints par rapport au plan (§4.1) | Plan de travail, pull requests fusionnées | Chaque jalon, et point hebdomadaire avec le mentor |
| Coûts | Euros engagés (0 €) ; quotas consommés (Gemini : requêtes du jour, sur 500) | Tableaux de bord AI Studio et Supabase | Chaque évaluation de l'assistant |
| Livrables | Fonctions intégrées à `main`, CI verte, image publiée | GitHub (pull requests, Actions, Packages) | À chaque fusion |
| Qualité des données | Rattachement des stations (99,8 % des entrées), trous de collecte, contrôles bloquants | `quality_report.json`, table `collector_runs` | À chaque `make data` ; collecte toutes les 15 min |
| Performances ML | WAPE par type de jour, couverture P90, rejeu (coupures évitées, exposition), taux de réponses conformes de l'assistant | MLflow (7 exécutions suivies), `reports/*.json` | À chaque évaluation |
| Exploitation | Santé de l'API (`/health`), latence par requête, échecs du collecteur | Journaux JSON (`X-Process-Time-Ms`), issue GitHub ouverte automatiquement en cas d'échec | En continu |

**Mode de reporting :**
- un point hebdomadaire avec le mentor : jalons, indicateurs, décisions à prendre ;
- un rapport JSON versionné et une exécution MLflow par évaluation, pour comparer d'une version à l'autre ;
- une alerte automatique (issue GitHub) quand la collecte échoue.

### 5.2 Outils et process de suivi

- **Suivi des expérimentations : MLflow**, en local et gratuit (base SQLite et fichiers).
  - Chaque évaluation de la prévision enregistre ses paramètres, ses 227 métriques, son rapport et ses modèles.
  - Chaque prévision de production, chaque rejeu et chaque évaluation de l'assistant sont tracés aussi.
  - Les exécutions portent le commit git et l'indication de modifications non commitées.
- **Reproductibilité** :
  - chaque étape est une commande (`make data`, `make graph`, `make eval-forecast`, `make forecast`, `make replay`, `make eval-agent`, `make eval-nlp`, `make bundle`) ;
  - les jeux de test (découpage du corpus d'annotation, cas de l'assistant) sont gelés et versionnés.
- **Gestion du code et collaboration** :
  - une branche par fonctionnalité, revue par pull request avant fusion ;
  - des messages de commit normalisés : type, raison, fichiers, validation effectuée.
- **Qualité** : intégration continue sur GitHub Actions à chaque pull request et fusion. Elle exécute le contrôle de style, 323 tests, et bloque si la couverture tombe sous 85 % (95 % actuellement). Elle construit aussi l'image Docker et la soumet à un test de fumée.
- **Exploitation** :
  - collecte planifiée et tracée (`collector_runs`) ;
  - alerte par issue GitHub ;
  - journaux JSON d'une ligne par requête.

Logfire, envisagé au départ, n'a pas été retenu : les journaux JSON et MLflow couvrent le besoin sans service tiers.

## 6. Conclusion & recommandations

**Décisions prises.**

| Décision | Raison | Preuve |
|---|---|---|
| Collecter l'historique des perturbations dès le premier jour | Aucune archive en open data | 7 023 messages collectés en une semaine |
| Prévoir le rapport à l'an dernier plutôt que le niveau | Données publiées avec 5 à 12 mois de retard | Évaluation avec le même décalage qu'en production |
| Garder le modèle malgré la défaite sur le pli de test | Choix fait sur la validation, gain net sur les jours particuliers | Expérience sur la croissance documentée |
| Graphe (station, ligne) avec perturbations placées sur le tronçon exact | Éviter les impasses sans fermer des lignes entières | 40 % d'itinéraires habituels coupés, tous évités |
| Assistant à outils et sortie typée, garde-fou déterministe | Chiffres traçables ; le modèle inventait un départ | 95,2 % de réponses conformes, aucun refus à tort |
| Gemini plutôt que Mistral | L'offre gratuite de Mistral n'inclut plus l'API | Erreur 402 documentée |
| Extraction des messages par LLM, règles en secours | Le plus juste sur les impacts ; chaque message n'est extrait qu'une fois | F1 des impacts : 0,97 contre 0,85 (CamemBERT) et 0,78 (règles), sur 60 messages annotés à la main |
| Services partagés et tables de service versionnées | Mêmes chiffres partout ; déploiement indépendant du pipeline | Image publiée par la CI ; interface sur 1,4 Mo de données |

**Perspectives d'évolution.**
- Utiliser aussi la période, les plages horaires et le bus de remplacement lus dans le texte, et mesurer le rattachement des noms extraits sur un échantillon annoté.
- Annoter davantage de messages pour renforcer CamemBERT, qui supprimerait la dépendance à un service externe.
- Calibrer les effets des perturbations et prévoir leur durée à partir de l'historique collecté.
- Étendre le graphe au RER et au tramway, puis traiter l'accessibilité.
- Modéliser le report de foule vers les lignes de rechange.

**Prochaines étapes recommandées.**
1. En situation réelle, valider les besoins par 3 à 5 entretiens usagers (grille en annexe), en particulier l'intérêt de l'arbitrage temps / affluence, et fixer une cible de satisfaction.
2. Ouvrir un pilote restreint sur l'interface déployée, avec suivi des quotas et des retours.
3. Suivre en production la part des perturbations placées par le LLM, par les règles et par les champs structurés.
4. Préparer le passage à une offre LLM payante sans réutilisation des données avant toute ouverture au public.

## 7. Annexes

- **Dépôt** : https://github.com/to-haladjian/metro_malin
- **Image Docker de l'API** : `ghcr.io/to-haladjian/metro_malin:latest`
- **Démonstration** : https://metromalin.streamlit.app/ (interface Streamlit, déployée sur Streamlit Community Cloud)
- **Documentation détaillée** :
  - `docs/sources.md` : inventaire des sources et licences ;
  - `docs/forecast.md` : prévision d'affluence ;
  - `docs/routing.md` : graphe, modèle de décision, rejeu ;
  - `docs/agent.md` : assistant, garde-fous, évaluation ;
  - `docs/annotation_guide.md` : guide d'annotation des messages ;
  - `docs/deployment.md` : déploiement.
- **Rapports d'évaluation** : `reports/forecast_evaluation.json`, `reports/route_replay.json`, `reports/agent_evaluation.json`, `reports/nlp_evaluation.json` (et `reports/nlp_evaluation_before_corrections.json`)
- **Analyse exploratoire** : `notebooks/ridership_exploration.ipynb`
- **Affinage de CamemBERT** : `notebooks/camembert_extraction.ipynb` (GPU gratuit Colab ou Kaggle)
- **Grille d'entretien proposée** (non utilisée, le projet étant fictif) :
  1. Quel est votre trajet habituel en métro, et à quelle heure ?
  2. Que faites-vous quand votre ligne est perturbée ?
  3. Accepteriez-vous un détour de quelques minutes pour éviter un quai bondé ? Jusqu'à combien ?
  4. Quelles informations vous manquent aujourd'hui pendant une perturbation ?
  5. Feriez-vous confiance à un assistant conversationnel pour choisir votre itinéraire ? À quelles conditions ?

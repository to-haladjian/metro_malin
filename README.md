# Métro Malin

Assistant pour le métro parisien. Il prévoit l'affluence par station, recommande des itinéraires qui tiennent compte des perturbations et de la foule, et les explique grâce à un agent LLM.

Projet personnel technique, réalisé uniquement avec des outils et services gratuits.

**Démo :** https://metromalin.streamlit.app/ · **Image Docker de l'API :** `ghcr.io/to-haladjian/metro_malin:latest`

## Avancement

| Brique | Contenu | État |
|---|---|---|
| Cadrage | Contexte, besoins et audit (rapport §1-2), vérification des sources | ✅ |
| Collecte info trafic | Collecteur PRIM → Supabase toutes les 15 minutes (GitHub Actions) | ✅ en production |
| Données d'affluence | Validations, stations, calendrier, météo, profils horaires (`make data`) ; analyse exploratoire | ✅ `notebooks/ridership_exploration.ipynb` |
| Compréhension des messages | Extraction des messages info trafic (tronçon, plage horaire, cause, effet) et rattachement aux stations ; comparaison règles / CamemBERT / LLM | en cours : [guide d'annotation](docs/annotation_guide.md), corpus tiré |
| Prévision d'affluence | Modèle par station et par jour, déclinaison horaire, indice d'affluence | en cours |
| Itinéraires | Graphe du métro et modèle de décision tenant compte des perturbations et de l'affluence | en cours |
| API | Exposition de la prévision et des itinéraires | à faire |
| Agent | Agent LLM et son évaluation | à faire |
| Interface et exploitation | Interface, déploiement, surveillance | à faire |
| Livrables | Rapport, présentation | à faire |

## Démarrage

Prérequis : [uv](https://docs.astral.sh/uv/), Python 3.11+.

```bash
make setup           # environnement virtuel + dépendances
make test            # tests (sans jeton ni base)
make check-sources   # chaque source de données répond-elle ?
make data            # télécharge les sources et construit data/processed/ (~2 min)
make graph           # graphe du métro : trajets, correspondances, fréquences (depuis le GTFS)
make eval-forecast   # évaluation chronologique de la prévision d'affluence (reports/)
make forecast        # prévision des 365 prochains jours + pointes habituelles
make replay          # rejeu des perturbations collectées : habituel / plus rapide / calme
make mlflow-ui       # exécutions suivies (évaluation, prévision, rejeu) sur http://127.0.0.1:5000
make app             # interface sur http://localhost:8501 (itinéraire, affluence, perturbations, assistant)
make bundle          # copie les tables de service dans data/serving/ (versionnées, pour le déploiement)
make docker-build    # image Docker de l'API (puis make docker-run)
make api             # API sur http://127.0.0.1:8000 (documentation interactive : /docs)
make eval-agent      # évaluation de l'assistant sur 42 questions (GEMINI_API_KEY, ~15 min)
make notebooks       # ré-exécute les notebooks
make annotation-corpus  # tire le corpus d'annotation des messages collectés (une seule fois : test gelé)
make preannotate     # suggestions du LLM pour le jeu d'entraînement (jamais le test)
make eval-nlp        # compare règles, CamemBERT et LLM sur le jeu de test annoté à la main
make extract-messages  # extraction par le LLM des messages du métro des dernières 24 h (GEMINI_API_KEY)
make help            # toutes les cibles
```

## API

`make api`, puis la documentation interactive sur http://127.0.0.1:8000/docs.

| Endpoint | Rôle |
|---|---|
| `GET /health` | État : stations, graphe, période de prévision, perturbations en direct disponibles |
| `GET /stations?q=chatelet` | Recherche de station (sans tenir compte des accents) |
| `GET /stations/{id}/forecast?date=2026-12-08` | Entrées prévues (P50, P90, en cas de grève) et indice d'affluence heure par heure |
| `GET /disruptions` | Perturbations du métro publiées en ce moment, placées sur le graphe |
| `POST /route` | k meilleurs itinéraires : aversion à la foule, scénario d'affluence, perturbations données ou en direct |
| `POST /agent/ask` | Question en langage naturel à l'assistant (en-tête `X-API-Key` obligatoire) |

```bash
curl -s -X POST http://127.0.0.1:8000/route -H 'Content-Type: application/json' \
  -d '{"origin": 72358, "destination": 71139, "depart_at": "2026-12-08T08:30:00", "crowd_aversion": 1, "live_disruptions": true}'
```

Sans `DATABASE_URL`, l'API fonctionne, mais sans les perturbations en direct (`/disruptions` répond 503). L'assistant nécessite `GEMINI_API_KEY` (offre gratuite de Google AI Studio) et `API_KEY` (clé à envoyer dans `X-API-Key`), voir `.env.example`. Sans `make forecast`, les itinéraires ne tiennent compte que du temps, et la réponse le précise.

## Mise en route du collecteur (étapes manuelles)

L'open data ne publie aucun historique des perturbations. Le collecteur le construit en enregistrant les messages info trafic toutes les 15 minutes. Plus il démarre tôt, plus l'historique disponible pour l'évaluation sera long.

1. **Jeton PRIM** : créer un compte sur prim.iledefrance-mobilites.fr et générer un jeton. Aucun abonnement spécifique à l'API *Messages Info Trafic – requête globale* n'est nécessaire.
2. **Base Supabase** : créer un projet gratuit `metro-malin`, puis dans *Connect*, copier l'URI **Session pooler** (port 5432) pour l'usage local.
3. `cp .env.example .env` et renseigner `PRIM_API_KEY` et `DATABASE_URL`. Remplacer `[YOUR-PASSWORD]` par le mot de passe **sans les crochets**. Les caractères spéciaux du mot de passe sont encodés automatiquement. Ne jamais versionner `.env`.
4. `make capture-sample` : enregistre une vraie réponse réduite dans `tests/fixtures/disruptions_real.json` et affiche sa structure. Le test `test_real_capture_is_parsed_and_linked` s'active automatiquement.
5. `make collect` deux fois : la table `disruptions` ne doit pas contenir de doublons, et `collector_runs` doit compter 2 lignes.
6. **GitHub** : créer le dépôt, puis ajouter les secrets `PRIM_API_KEY` et `DATABASE_URL`. Ajouter aussi `GEMINI_API_KEY` (facultatif) : le job d'extraction lit alors chaque nouveau message du métro avec le LLM ; sans elle, les messages sont lus par les règles. Pour `DATABASE_URL`, utiliser l'URI **Transaction pooler** (port 6543) : les runners GitHub sont en IPv4 et la connexion directe Supabase est en IPv6. Pousser, puis lancer *Actions → Collecte info trafic → Run workflow*.

## Structure

```
src/metro_malin/
  config.py            URLs des sources, lecture des secrets
  logging_setup.py     logs JSON sur une ligne
  api/
    app.py             endpoints, journal JSON et latence de chaque requête
    resources.py       chargement au démarrage ; flux des perturbations publiées (cache 1 min)
    schemas.py         modèles des requêtes et réponses
    services.py        logique partagée par l'API et l'assistant (mêmes chiffres partout)
  agent/
    agent.py           assistant Pydantic AI : outils, consignes, réponse typée
    models.py          choix du LLM (Gemini ou Mistral), espacement des requêtes, nouvelles tentatives
    evaluate.py        `make eval-agent` : 42 cas, contrôles déterministes, IC bootstrap
  linking.py           noms de stations tels qu'écrits -> stations GTFS (rapidfuzz, abréviations)
  nlp/
    corpus.py          corpus d'annotation : messages distincts, gabarits, découpage train/test
    schema.py          format d'annotation commun (segments, effet, cause, jours, indicateurs)
    label_studio.py    conversions avec Label Studio (positions des segments)
    rules.py           approche par règles
    llm.py             approche LLM (consignes tirées du guide)
    assemble.py        segments -> impacts (règles d'assemblage du guide)
    preannotate.py     `make preannotate` : suggestions pour le jeu d'entraînement
    camembert.py       approche CamemBERT : étiquettes BIO, classifieurs de l'effet et des choix
    evaluate.py        `make eval-nlp` : F1 par segment et par impact, choix, IC bootstrap
    live.py            extraction par le LLM des messages collectés, une fois par texte, stockée pour l'itinéraire
  ui/
    state.py           tables chargées une fois, horloge, assistant, secrets Streamlit
    components.py      sélecteurs de station, couleurs des lignes, échelle d'affluence, carte d'itinéraire
    pages/             itinéraire, affluence, perturbations, assistant, à propos
streamlit_app.py       point d'entrée de l'interface (aussi pour Streamlit Community Cloud)
requirements.txt       dépendances de l'interface déployée
Dockerfile             image de l'API (tables de data/serving/), construite et testée en CI
  serving.py           lot de tables de service (data/serving/) et choix du dossier de données
  tracking.py          suivi MLflow local (SQLite), désactivable
  collect/
    prim.py            client PRIM (réessais, délai d'attente) + normalisation
    store.py           tables disruptions / collector_runs / message_extractions, upsert idempotent
    run.py             une exécution complète, tracée même en cas d'échec
  data/
    sources.py         téléchargements (une fois, écriture atomique)
    validations.py     lecture de toutes les variantes, rattachement portique -> station
    gtfs.py            stations et horaires du métro depuis le GTFS
    calendar.py        fériés, vacances scolaires, type de jour IDFM, JO
    weather.py         météo quotidienne
    profiles.py        profils horaires par station et type de jour
    build.py           `make data` : tables de data/processed/ + rapport qualité
  graph/
    build.py           `make graph` : nœuds (station, ligne), trajets, correspondances, fréquences par heure
    disruptions.py     perturbation d'une ligne -> tronçons coupés, arrêts non desservis, ralentissements
    route.py           k meilleurs itinéraires : temps, attente, correspondances, λ x affluence
    prim_disruptions.py  perturbation PRIM collectée -> partie du graphe (quais, libellé court)
    text_disruptions.py  la même, placée depuis le texte du message (impacts extraits, noms -> stations de la ligne)
    replay.py          `make replay` : rejeu des perturbations, IC bootstrap par perturbation
  forecast/
    features.py        niveau de référence (même période l'an dernier), calendrier, croissance, grèves
    model.py           LightGBM quantile P50 / P90
    evaluate.py        `make eval-forecast` : 2 plis chronologiques, 3 références naïves, IC bootstrap
    predict.py         `make forecast` : prévision de l'année à venir
    crowding.py        indice d'affluence horaire (1 = pointe habituelle de la station)
notebooks/
  ridership_exploration.ipynb   analyse exploratoire de l'affluence
  camembert_extraction.ipynb    approche CamemBERT (à exécuter sur un GPU gratuit Kaggle ou Colab)
scripts/
  collect_disruptions.py   point d'entrée du cron
  capture_sample.py        capture d'une vraie réponse PRIM comme fixture
  check_sources.py         vérification des sources (lecture seule)
tests/                     PRIM simulé (httpx MockTransport), SQLite en mémoire
.github/workflows/
  ci.yml                   lint + tests + seuil de couverture ; image Docker testée, publiée sur GHCR depuis main
  collect.yml              cron 15 min + issue en cas d'échec
docs/
  rapport/rapport.md       rapport de conduite de projet (source)
  sources.md               inventaire des sources et licences
  forecast.md              méthode et résultats de la prévision d'affluence
  routing.md               graphe, modèle de décision et rejeu des perturbations
  agent.md                 assistant : conception, garde-fous, évaluation
  deployment.md            déploiement de l'interface (Streamlit Community Cloud) et de l'API (Docker)
  annotation_guide.md      guide d'annotation des messages info trafic
reports/forecast_evaluation.json  scores de la prévision (validation et test)
reports/route_replay.json         résultats du rejeu des perturbations
reports/agent_evaluation.json     évaluation de l'assistant (42 cas)
data/agent_eval/cases.jsonl       cas d'évaluation de l'assistant
data/serving/                     tables de service versionnées (ODbL, © Île-de-France Mobilités)
data/annotation/split.csv         découpage train/test gelé du corpus d'annotation (identifiants uniquement)
  pitch_mentor.md          proposition pour la session de mentorat
```

## Données et licences

Validations et référentiels © Île-de-France Mobilités (ODbL / Licence Ouverte), PRIM, Open-Meteo (CC BY 4.0). Le détail est dans [docs/sources.md](docs/sources.md).

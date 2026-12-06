# Métro Malin

Assistant pour le métro parisien. Il prévoit l'affluence par station, recommande des itinéraires qui tiennent compte des perturbations et de la foule, et les explique grâce à un agent LLM.

Projet personnel technique, réalisé uniquement avec des outils et services gratuits.

## Avancement

| Brique | Contenu | État |
|---|---|---|
| Cadrage | Contexte, besoins et audit (rapport §1-2), vérification des sources | ✅ |
| Collecte info trafic | Collecteur PRIM → Supabase toutes les 15 minutes (GitHub Actions) | ✅ en production |
| Données d'affluence | Validations, stations, calendrier, météo, profils horaires (`make data`) ; analyse exploratoire | ✅ `notebooks/ridership_exploration.ipynb` |
| Compréhension des messages | Extraction des messages info trafic (tronçon, plage horaire, cause, effet) et rattachement aux stations ; comparaison règles / CamemBERT / LLM | en cours |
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
make notebooks       # ré-exécute les notebooks
make help            # toutes les cibles
```

## Mise en route du collecteur (étapes manuelles)

L'open data ne publie aucun historique des perturbations. Le collecteur le construit en enregistrant les messages info trafic toutes les 15 minutes. Plus il démarre tôt, plus l'historique disponible pour l'évaluation sera long.

1. **Jeton PRIM** : créer un compte sur prim.iledefrance-mobilites.fr et générer un jeton. Aucun abonnement spécifique à l'API *Messages Info Trafic – requête globale* n'est nécessaire.
2. **Base Supabase** : créer un projet gratuit `metro-malin`, puis dans *Connect*, copier l'URI **Session pooler** (port 5432) pour l'usage local.
3. `cp .env.example .env` et renseigner `PRIM_API_KEY` et `DATABASE_URL`. Remplacer `[YOUR-PASSWORD]` par le mot de passe **sans les crochets**. Les caractères spéciaux du mot de passe sont encodés automatiquement. Ne jamais versionner `.env`.
4. `make capture-sample` : enregistre une vraie réponse réduite dans `tests/fixtures/disruptions_real.json` et affiche sa structure. Le test `test_real_capture_is_parsed_and_linked` s'active automatiquement.
5. `make collect` deux fois : la table `disruptions` ne doit pas contenir de doublons, et `collector_runs` doit compter 2 lignes.
6. **GitHub** : créer le dépôt, puis ajouter les secrets `PRIM_API_KEY` et `DATABASE_URL`. Pour ce dernier, utiliser l'URI **Transaction pooler** (port 6543) : les runners GitHub sont en IPv4 et la connexion directe Supabase est en IPv6. Pousser, puis lancer *Actions → Collecte info trafic → Run workflow*.

## Structure

```
src/metro_malin/
  config.py            URLs des sources, lecture des secrets
  logging_setup.py     logs JSON sur une ligne
  collect/
    prim.py            client PRIM (réessais, délai d'attente) + normalisation
    store.py           tables disruptions / collector_runs, upsert idempotent
    run.py             une exécution complète, tracée même en cas d'échec
  data/
    sources.py         téléchargements (une fois, écriture atomique)
    validations.py     lecture de toutes les variantes, rattachement portique -> station
    gtfs.py            stations et horaires du métro depuis le GTFS
    calendar.py        fériés, vacances scolaires, type de jour IDFM, JO
    weather.py         météo quotidienne
    profiles.py        profils horaires par station et type de jour
    build.py           `make data` : tables de data/processed/ + rapport qualité
notebooks/
  ridership_exploration.ipynb   analyse exploratoire de l'affluence
scripts/
  collect_disruptions.py   point d'entrée du cron
  capture_sample.py        capture d'une vraie réponse PRIM comme fixture
  check_sources.py         vérification des sources (lecture seule)
tests/                     PRIM simulé (httpx MockTransport), SQLite en mémoire
.github/workflows/
  ci.yml                   lint + tests + seuil de couverture
  collect.yml              cron 15 min + issue en cas d'échec
docs/
  rapport/rapport.md       rapport de conduite de projet (source)
  sources.md               inventaire des sources et licences
  pitch_mentor.md          proposition pour la session de mentorat
```

## Données et licences

Validations et référentiels © Île-de-France Mobilités (ODbL / Licence Ouverte), PRIM, Open-Meteo (CC BY 4.0). Le détail est dans [docs/sources.md](docs/sources.md).

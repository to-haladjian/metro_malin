# Prévision des entrées par station et indice d'affluence

## Le problème

L'itinéraire tient compte de l'affluence prévue dans chaque station traversée. Il faut donc prévoir les entrées de chaque station, jour par jour, puis heure par heure.

**La contrainte qui façonne tout le reste : l'horizon.** Les validations sont publiées avec plusieurs mois de retard. Les données s'arrêtent au 30/06/2026, alors que l'assistant sert des trajets en décembre 2026. Une prévision porte donc toujours **à 5 à 12 mois**. Cela a deux conséquences :
- les entrées de la semaine précédente ne sont jamais connues, alors que celles de l'année précédente le sont ;
- la météo à cet horizon n'est pas connue non plus. L'analyse exploratoire a d'ailleurs montré qu'elle explique peu les écarts.

## Méthode

**Cible.** Le modèle prévoit le **rapport, en log, entre les entrées et un niveau de référence** : la moyenne des entrées de la station, sur le même type de jour IDFM, à ±14 jours de la même date un an plus tôt (364 jours, pour que les jours de semaine coïncident). Quand ce niveau manque (station récente, type de jour absent l'an dernier), la référence se replie sur la même classe de jour (semaine, samedi, dimanche), puis sur les 91 derniers jours connus.

**Variables.**
- **Calendrier du jour prévu** : type de jour, jour de la semaine, saison, jour férié, vacances scolaires, pont, semaine de Noël, JO.
- **Calendrier du jour de référence** : Pâques ou un férié l'an dernier n'est pas forcément cette année.
- **Station** : identité, nombre de lignes, ancienneté.
- **Croissance récente** de la station, sur un an.
- **Indicateur de grève.** En production, il vient des messages info trafic dont la cause est un mouvement social.

**Modèle.** LightGBM quantile, P50 et P90. Le P90 sert de scénario « chargé » : envoyer quelqu'un dans une foule sous-estimée coûte plus cher qu'un détour inutile.

**Pas de fuite par construction.** L'historique est tronqué à la date de coupure avant tout calcul. La fonction qui construit les variables refuse un historique qui dépasse cette date, ainsi qu'un horizon supérieur à un an. Les jours de grève sont repérés sur le total du réseau (sous 60 % du niveau habituel, hors fériés et Noël), puis retirés des niveaux de référence.

**Validation chronologique avec le même décalage qu'en production.**

| Pli | Historique jusqu'au | Période prévue | Rôle |
|---|---|---|---|
| Validation | 31/12/2024 | 01/07/2025 → 31/12/2025 | Nombre d'arbres (arrêt anticipé) |
| Test | 30/06/2025 | 01/01/2026 → 30/06/2026 | Scores rapportés |

**Références naïves**, calculées sur le même historique tronqué :
- les 4 dernières semaines, même jour de la semaine ;
- la moyenne par type de jour sur la dernière année ;
- **la même période l'an dernier**, c'est-à-dire le niveau de référence seul.

## Résultats

WAPE : somme des erreurs absolues / somme des entrées. Entre parenthèses, le biais : une valeur positive signifie une surestimation. Résultats complets : `reports/forecast_evaluation.json`.

| Jours | Validation : modèle | Validation : meilleure référence | Test : modèle | Test : meilleure référence |
|---|---|---|---|---|
| Tous | **13,9 %** (−4,9 %) | 17,5 % (même période l'an dernier) | 12,8 % (+5,8 %) | **11,7 %** (même période l'an dernier) |
| Jours ouvrés normaux | **8,6 %** | 11,3 % | 10,6 % | **9,1 %** |
| Vacances scolaires | **20,1 %** | 24,0 % | 15,4 % | **13,3 %** |
| Dimanches et fériés | **18,3 %** | 23,5 % | **19,6 %** | 21,5 % |
| Semaine de Noël | **24,5 %** | 24,9 % | **17,9 %** | 22,4 % |
| Stations récentes | **24,9 %** | 25,1 % | **13,5 %** | 15,1 % |

- **Écart de WAPE entre le modèle et la meilleure référence** (IC à 95 %, bootstrap sur les jours prévus) :
  - validation : −3,6 points [−4,0 ; −3,2] ;
  - test : **+1,0 point [+0,4 ; +1,6]**. Le modèle fait significativement moins bien sur ce pli.
- **Couverture du P90** : 82 % en validation, 94 % en test (cible : 90 %).
- **Erreur par station** (test) : WAPE médiane de 11 %, 9e décile à 19,5 %.

## Ce que montrent ces résultats

**Le modèle apporte surtout sur les jours particuliers.** Il bat nettement les références les dimanches et fériés, la semaine de Noël et sur les stations récentes, dans les deux plis. Ce sont les jours où un simple « comme l'an dernier » se trompe le plus.

**Le niveau général du réseau n'est pas prévisible à cet horizon.**
- La fréquentation a crû d'environ 10 % entre 2024 et 2025, puis d'environ 4 à 6 % entre 2025 et 2026.
- Le modèle a appris la forte croissance passée. Il surestime donc 2026 de 6 %, et c'est ce biais qui lui fait perdre le pli de test sur les jours ordinaires.

Une expérience a séparé ce niveau des effets de calendrier, en testant trois hypothèses de croissance explicites :

| Hypothèse de croissance | WAPE validation | WAPE test |
|---|---|---|
| Aucune | 16,8 % | 11,6 % |
| Moitié de la croissance récente | 15,3 % | 11,9 % |
| Croissance récente maintenue | 14,1 % | 13,4 % |
| Modèle retenu (croissance apprise) | **13,9 %** | 12,8 % |

L'hypothèse qui convient à une année échoue l'autre. **Le choix s'est fait sur la validation seule** : le modèle retenu y est le meilleur, et il est aussi le meilleur en moyenne sur les deux années. Par transparence : le pli de test a été consulté pour ces variantes, et le choix n'en tient pas compte.

**Les grèves ne s'apprennent pas** : il n'y en a qu'une dizaine par an au plus. Le scénario « grève annoncée » applique donc un facteur explicite, la médiane du trafic restant les jours de grève passés : **20,5 %** du trafic habituel. La sévérité réelle varie de 10 % à 55 % selon le mouvement et les lignes touchées.

## De la prévision à l'indice d'affluence

    indice = entrées prévues dans l'heure / entrées de l'heure de pointe habituelle d'un jour ouvré, pour cette station

- Les entrées horaires sont la prévision journalière multipliée par le profil horaire de la station, pour ce type de jour. Une station sans profil prend le profil moyen du réseau.
- **1 veut dire « aussi chargé qu'une pointe ordinaire de semaine dans cette station »**. Un mardi à 8 h 30, l'indice médian vaut 1,02 ; un mardi à 14 h, 0,42. Un dimanche à 15 h, Abbesses monte à 1,77 (effet touristique). Le 24 décembre à 18 h, Chaussée d'Antin - La Fayette atteint 1,25.
- **Pourquoi l'erreur de niveau pèse peu sur l'itinéraire** : l'indice compare chaque station à elle-même. Une surestimation de 6 % sur tout le réseau déplace toutes les stations dans le même sens, et change rarement l'itinéraire le moins chargé.
- **Limite à dire au voyageur** : les validations comptent les entrées, pas la charge à bord ni les correspondances. L'indice approche l'affluence sur les quais.

## Production

- `make eval-forecast` produit `reports/forecast_evaluation.json`, avec les deux plis et le nombre d'arbres retenu.
- `make forecast` entraîne le modèle sur tout l'historique et prévoit les 365 jours suivants pour 320 stations : `forecast_daily.parquet`, avec p50, p90 et p50_strike. Il calcule aussi `usual_peak.parquet` et enregistre les modèles. Il n'y a qu'une station en démarrage à froid : Villejuif - Gustave Roussy, ouverte après la coupure du pli de validation.
- **Suivi des expériences** avec MLflow, en local et gratuitement : base SQLite `mlflow.db` et fichiers dans `mlruns/`, ouverts avec `make mlflow-ui`. Chaque évaluation enregistre ses paramètres (modèle, variables, plis), ses 227 métriques, le rapport et les modèles du pli de test. Chaque prévision de production enregistre sa date de coupure, son nombre d'arbres, son facteur grève et ses modèles. Les exécutions portent le commit git et l'indication de modifications non commitées.
- La fonction `forecast.crowding.crowding_index(...)` fournit à `graph.route.Network.plan(crowding=...)` l'indice de chaque station pour une heure donnée.

## Pistes

- **Le niveau.** Remettre à jour la prévision à chaque nouveau trimestre publié. Un indicateur plus récent (comptages publiés plus tôt, fréquentation d'autres modes) réduirait l'horizon.
- **Les grèves.** Relier chaque grève aux lignes citées par les messages pour moduler le facteur.
- **Les événements** (concerts, salons) près des stations : OpenAgenda, déjà repéré dans les sources.

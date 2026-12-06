# Tables de service

Ce dossier contient les tables dont l'API et l'interface ont besoin pour fonctionner sans rejouer le pipeline : graphe du métro, fréquences, couleurs des lignes, prévision d'affluence sur un an et profils horaires. On le régénère avec `make bundle` après `make data`, `make graph`, `make eval-forecast` et `make forecast`.

`manifest.json` indique, pour chaque fichier, sa taille et son empreinte SHA-256, ainsi que la date de coupure et la période de la prévision.

## Licences

- **Prévisions, profils horaires et pointes habituelles** (`forecast_daily`, `hourly_profiles`, `usual_peak`) : base de données dérivée des validations d'Île-de-France Mobilités, publiées sous licence **ODbL**. Ces fichiers sont diffusés sous la même licence (ODbL), avec l'attribution « © Île-de-France Mobilités ».
- **Stations, graphe, fréquences, quais et couleurs des lignes** (`stations`, `metro_*`) : dérivés du GTFS et du référentiel des arrêts d'Île-de-France Mobilités (Licence Mobilités / Licence Ouverte), avec la même attribution.

Ces tables sont des estimations. L'affluence est prévue à partir des entrées en station : elle ne mesure ni la charge à bord ni la situation en temps réel.

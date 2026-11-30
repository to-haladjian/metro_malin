# Inventaire des sources de données

Vérifié le 30/11/2026 avec `make check-sources` (lecture seule, sans compte sauf PRIM).

| Source | Contenu | Accès | Fréquence de mise à jour | Licence | Usage dans le projet |
|---|---|---|---|---|---|
| IDFM : *Validations réseau ferré – nombre de validations par jour* (4 jeux trimestriels) | Entrées par jour, par arrêt (`ida`, `libelle_arret`) et par catégorie de titre (`nb_vald`) | API Explore v2.1 Opendatasoft, sans compte | Trimestrielle, avec plusieurs mois de décalage. Aujourd'hui : 01/07/2025 → 30/06/2026 | ODbL | Variable cible (affluence journalière par station) |
| IDFM : *histo-validations-reseau-ferre* | Archives annuelles en zip, 2015 → 2025 | Fichiers liés aux enregistrements du jeu | Annuelle | ODbL | Historique d'entraînement (2022+ hors COVID ; 2019 comme référence pré-COVID) |
| IDFM : *Validations réseau ferré – profils horaires par jour type* | Part des validations par tranche horaire (`trnc_horr_60`) et type de jour (`cat_jour` : JOHV, SAHV, DIJFP, JOVS, SAVS) | API Explore v2.1 | Trimestrielle | ODbL | Passage du journalier à l'horaire |
| GTFS IDFM (`IDFM-gtfs.zip`, ~150 Mo) | Arrêts, lignes, horaires, correspondances (`transfers.txt`) | Téléchargement direct, référencé sur transport.data.gouv.fr (le jeu du portail IDFM exige un compte) | Quotidienne | À confirmer sur la fiche transport.data.gouv.fr (le portail IDFM affiche « Licence Mobilité ») | Construction du graphe du métro |
| IDFM : *referentiel-arret-tc-idf*, *arrets*, *arrets-lignes* | Référentiel des arrêts et identifiants | API Explore v2.1 | Régulière | Licence Ouverte v2.0 (référentiel) | Jointure validations ↔ GTFS |
| PRIM : *Messages Info Trafic – requête globale* | Perturbations en cours et programmées (cause, gravité, périodes, lignes et arrêts touchés), tous modes confondus : environ 850 perturbations et 1,6 Mo par appel au 30/11/2026 | API, compte et jeton gratuits (sans abonnement spécifique), en-tête `apikey` | Temps réel | Conditions PRIM | Collecte de l'historique des perturbations (cron 15 min) + outil de l'agent |
| Open-Meteo (archive et prévision) | Température, précipitations par jour ou par heure | API sans clé | Quotidienne | CC BY 4.0 | Variables météo |
| Jours fériés (`holidays`) et vacances scolaires (data.education.gouv.fr) | Calendrier | Bibliothèque / API | Annuelle | Licence Ouverte | Variables calendrier |
| OpenAgenda via Opendatasoft | Événements publics géolocalisés | API sans compte | Quotidienne | Licence Ouverte | Variables événements (grands événements près des stations) |

## Constats de la construction du jeu de données

Détail et chiffres dans `notebooks/ridership_exploration.ipynb` et `data/processed/quality_report.json`.

- **Formats hétérogènes** : séparateur, encodage, nom de colonne d'identifiant et format de date
  changent d'un fichier à l'autre ; les fichiers de 2025 sont en Excel. Chaque variante observée est
  couverte par un test.
- **Identifiant de station instable** : de mi-2022 à mi-2025, des portiques sont publiés sous un
  identifiant périmé ou celui d'une station voisine. Le rattachement se fait par code d'arrêt, vers
  l'identifiant le plus récent connu du GTFS, puis est contrôlé en comparant libellé et nom de station.
- **Réseaux distincts** : les stations de la ligne 14 partagées avec le Grand Paris Express sont publiées
  sous les réseaux 760 (Orly), 761 (Villejuif - Gustave Roussy) et 762 (Saint-Denis - Pleyel).
- **Couverture** : 320 stations sur 321, 99,8 % des entrées rattachées. Cluny - La Sorbonne n'a pas de
  portique propre. Manquent les neuf premiers mois de Villejuif - Gustave Roussy et mars 2026 pour Orly.
- **Fermetures** : des absences de plusieurs semaines (travaux, JO, grèves) ne sont pas imputées.

## Points de vigilance

- **Les validations comptent des entrées, pas des voyages** : ni les sorties, ni les correspondances internes au réseau, ni la fraude. Elles servent d'indicateur d'affluence en station, pas de charge dans les trains.
- **Décalage de publication** : les données d'un trimestre arrivent plusieurs mois plus tard. Le modèle prévoit donc à partir du calendrier, de la météo et des événements, sans s'appuyer sur les validations récentes.
- **ODbL (partage à l'identique)** : toute base dérivée publiée doit rester sous ODbL et citer IDFM.
- **Changements du réseau** : les prolongements de 2024 (ligne 14 notamment) créent des stations sans historique, qui demandent une stratégie de démarrage à froid.
- **Quotas PRIM** : la collecte toutes les 15 minutes représente environ 96 appels par jour. Le quota du jeton est visible dans l'espace PRIM.

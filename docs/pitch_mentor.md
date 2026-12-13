# Projet personnel technique : « Métro Malin »

*Proposition pour validation en première session de mentorat.*

## Le problème
Quand une ligne de métro est perturbée ou qu'une station s'annonce saturée, les calculateurs d'itinéraire classiques optimisent surtout le temps de trajet. Le voyageur ne voit pas l'affluence prévue sur les alternatives proposées.

**Question métier :** *« La ligne X est perturbée, ou telle station sera bondée. Quel est le meilleur trajet de A à B, compte tenu du temps, des correspondances et de l'affluence ? »*

## Ce que je construis
1. **Prévision d'affluence** par station et par jour, déclinée par heure : LightGBM avec quantiles P50/P90, validation chronologique. Données : validations IDFM 2015 → 2026.
2. **Modèle de décision** : graphe du métro (nœud = station × ligne, arête = trajet ou correspondance) construit depuis le GTFS. Itinéraires multicritères : temps + λ × affluence + pénalité de correspondance, avec les segments perturbés retirés.
3. **Agent LLM** (Pydantic AI + Mistral, offre gratuite) qui orchestre des outils : perturbations en direct (PRIM), prévision, itinéraire, historique SQL. Il refuse ce qui sort de son périmètre.
4. **Industrialisation** : API FastAPI, interface Streamlit (carte + chat), CI/CD, collecte planifiée et surveillance de dérive.

## Pourquoi ce projet
- Il **consolide** mes compétences de la formation : régression et prévention de la fuite de données, métrique fondée sur un coût métier asymétrique, API testée, mise en production et surveillance, outils LLM et évaluation, validation chronologique et chaîne complète des données jusqu'à l'interface.
- Il **comble les axes de progrès** de ma carte mentale : algorithmes de graphe (nouveau) et intervalles de confiance sur de petits jeux d'évaluation (bootstrap).
- Il utilise des **données réelles, ouvertes et vivantes**, avec un vrai décalage de distribution : grèves, JO 2024, prolongement de la ligne 14.

## Faisabilité (vérifiée)
- Toutes les sources répondent sans compte, sauf PRIM (gratuit) : `make check-sources`.
- L'historique des perturbations n'existe pas en open data. Un collecteur tourne donc toutes les 15 minutes depuis le début du projet (GitHub Actions → Supabase, gratuit).
- **Coût total : 0 €** (offres gratuites uniquement).

## Indicateurs de réussite
- **Prévision** : MAE inférieure à la meilleure référence naïve, y compris les jours particuliers ; couverture P90 proche de 90 %.
- **Décision** : sur environ 30 perturbations rejouées, baisse de l'exposition à l'affluence par rapport à un itinéraire « temps seul », pour un surcoût de temps médian limité.
- **Agent** : exactitude des appels d'outils, taux de refus correct, cohérence des chiffres, avec IC à 95 %.

## Questions pour le mentor
1. Le périmètre (métro seul ; RER et accessibilité en perspectives) est-il suffisant pour le projet personnel technique ?
2. Le rapport de conduite de projet peut-il s'appuyer sur un commanditaire fictif (une équipe produit d'application voyageurs) ?
3. Quel niveau de détail est attendu pour la démonstration en soutenance ?

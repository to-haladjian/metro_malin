# Itinéraires : graphe, modèle de décision et rejeu des perturbations

## Le graphe du métro

Le graphe est construit depuis le GTFS (`make graph`).

- **Un nœud est un couple (station, ligne)** : changer de ligne coûte du temps.
- **405 nœuds** couvrent les 321 stations.
- **771 arêtes de trajet** portent le temps médian entre deux départs successifs, arrêt en station compris.
- **309 arêtes de correspondance** portent le temps de marche du GTFS (`transfers.txt`), entre quais d'une même station ou vers une station voisine.
- **Le nombre de départs par heure** est connu pour chaque station, ligne et type de jour (semaine, samedi, dimanche ou férié). Le jour de référence de chaque type est celui du fichier qui compte le nombre médian de trajets.

**Contrôles bloquants à la construction :**
- toutes les stations sont présentes ;
- les trajets de chaque ligne forment une ligne d'un seul tenant ;
- tout nœud atteint tout autre nœud.

Le deuxième contrôle a révélé une erreur. Le GTFS donne aussi des marches entre stations voisines d'une même ligne (Cité ↔ Saint-Michel sur la 4). Elles écrasaient le trajet en train entre les mêmes nœuds. Les trajets sont désormais prioritaires, et 18 marches sont écartées.

## Le modèle de décision

    coût = trajet + attente + marche + pénalité × correspondances + λ × exposition à la foule

- **L'attente** vaut la moitié de l'intervalle entre deux trains, à l'heure et pour le type de jour du départ.
- **L'exposition à la foule** compte les minutes de trajet et d'attente, pondérées par l'indice d'affluence prévu (voir `docs/forecast.md`). Un indice de 1 correspond à la pointe habituelle d'un jour ouvré dans la station.
- **λ (aversion à la foule)** traduit la tolérance du voyageur. Avec λ = 0, seul le temps compte. Avec λ = 1, une minute dans une foule de pointe compte double.
- **Les k meilleurs itinéraires** sont calculés par l'algorithme de Yen. Ne sont proposés que ceux dont les suites de lignes diffèrent. Un itinéraire qui coûte plus de 1,5 fois le meilleur n'est pas proposé (pas de détour absurde).
- **Les perturbations** modifient le graphe :
  - *interrompu* : le tronçon est retiré ;
  - *non desservi* : les trains passent, mais on ne monte, ne descend ni ne change à cet endroit ;
  - *ralenti, perturbé, train arrêté, trafic allégé* : les temps de trajet et d'attente sont multipliés. Ces coefficients sont des hypothèses de planification, présentées comme des estimations.

## Placer les perturbations en direct depuis le texte

Les champs structurés de PRIM donnent la ligne, un libellé court et la liste des quais concernés. Ils ne disent pas ce qu'est chaque station citée : borne du tronçon coupé, station fermée, ou seulement lieu de l'incident. Ils ne donnent qu'un effet par message. Le texte le dit : « interrompu entre Gambetta et République et perturbé sur le reste de la ligne » est un tronçon coupé **et** une ligne perturbée.

**Fonctionnement** (`graph/text_disruptions.py`, `nlp/live.py`) :
1. **À la collecte**, un job du workflow extrait chaque nouveau message du métro avec le LLM, une seule fois par texte (table `message_extractions`). Le volume (environ 64 nouveaux messages distincts par jour, 119 au plus) tient dans l'offre gratuite de Gemini. Un message en échec, ou en attente à cause du quota, est repris à l'exécution suivante.
2. **À l'itinéraire**, chaque message est lu depuis l'extraction du LLM si elle existe, sinon par les règles, instantanément. Ses impacts (règles d'assemblage du guide d'annotation) sont placés sur le graphe : chaque nom est rattaché à une station **de la ligne concernée**, et un impact n'est retenu que si tous ses noms sont rattachés avec assurance.
3. **Sinon**, les champs structurés prennent le relais : lire le texte ne fait jamais perdre une perturbation. Chaque perturbation indique comment elle a été placée (`placed_by` : `llm`, `rules` ou `prim`).

Le lieu de l'incident n'est pas un impact. Les effets sans conséquence sur le graphe du métro (bus dévié, accès fermé alors que les trains s'arrêtent) sont ignorés. Le sens n'est pas utilisé : une perturbation dans un seul sens bloque les deux, ce qui est prudent.

**Comparaison avec le placement par champs structurés** (1 341 messages distincts du métro collectés du 30/11 au 19/12/2026, lecture seule) :

| Lecture du texte | Même placement | Texte non plaçable (repli) | Texte plus étroit | Texte plus large | Autre |
|---|---|---|---|---|---|
| Règles, 1 341 messages | 82,2 % | 10,1 % | 4,0 % | 3,3 % | 0,4 % |
| LLM, 40 messages les plus récents | 92,5 % | 0 % | 2,5 % | 2,5 % | 2,5 % |
| Règles, les mêmes 40 messages | 80,0 % | 5,0 % | 12,5 % | 0 % | 2,5 % |

Les écarts examinés vont dans le bon sens :
- **plus étroit** : « les arrêts ne sont pas desservis à Saint-Philippe-du-Roule, Miromesnil et Saint-Augustin » ferme ces trois stations. Les champs structurés fermaient tout le tronçon entre les deux plus éloignées, stations desservies comprises ;
- **plus large** : le texte ajoute « perturbé sur le reste de la ligne », que les champs structurés ignorent.

Sans référence annotée pour ces messages, cette comparaison mesure un accord, pas une exactitude. L'exactitude de l'extraction est mesurée sur le jeu de test annoté à la main (`make eval-nlp`).

## Le rejeu des perturbations collectées

**Données.** Le rejeu porte sur 686 perturbations du métro collectées entre le 30/11 et le 06/12/2026 (18 h 52 UTC). Le rejeu lit la base en direct : le rapport enregistre la date de fin de collecte (`collected_until`), et chaque exécution est tracée dans MLflow. Chaque perturbation y est placée sur le graphe grâce à ses champs structurés : quais concernés et libellé court. Les résultats ci-dessous ont été obtenus ainsi, avant que le texte soit lu ; les itinéraires en direct lisent désormais le texte (section précédente).

- 546 perturbations sont distinctes par ligne, effet, stations et heure. Une seule n'a pas pu être placée, car son libellé n'indique aucun effet.
- Le rejeu en prend au plus 15 par effet, soit **75 perturbations**.
- Pour chacune, il tire jusqu'à 5 trajets parmi les stations proches, dont l'itinéraire habituel passe par la partie perturbée : **374 trajets** au total.

**Stratégies comparées**, au moment où la perturbation était en cours et avec la prévision d'affluence de ce jour et de cette heure :
- **habituel** : l'itinéraire le plus rapide en temps normal, emprunté quand même ;
- **plus rapide** : le plus rapide compte tenu de la perturbation ;
- **calme (λ)** : celui qui tient aussi compte de l'affluence, pour λ = 0,5, 1, 2 et 4.

Les intervalles de confiance à 95 % sont obtenus par bootstrap sur les perturbations, car les trajets d'une même perturbation ne sont pas indépendants. Résultats complets : `reports/route_replay.json`.

## Résultats

**Tenir compte de la perturbation, c'est surtout éviter les impasses.**
- **40 % des itinéraires habituels** sont coupés [29 % ; 51 %] : tous ceux qui passent par un tronçon interrompu ou une station fermée.
- Quand l'itinéraire habituel n'est pas coupé, un ralentissement ou un train arrêté ne lui fait perdre que 0,4 minute en moyenne par rapport au meilleur choix.
- **23 % des trajets n'ont aucun itinéraire en métro** sous la perturbation. Le trajet part ou arrive à la station fermée, ou au-delà de la coupure sur une branche desservie par une seule ligne. Le graphe ne contient que le métro : le RER, le bus ou la marche vers une station voisine prendraient le relais.

**Éviter la foule : un gain réel mais modeste.**

| λ | Trajets déviés | Exposition évitée [IC 95 %] | Minutes en plus (moyenne) |
|---|---|---|---|
| 0,5 | 5 % | 2,3 % [0,8 ; 4,0] | −0,01 |
| 1 | 7 % | 2,9 % [1,4 ; 4,7] | 0,00 |
| 2 | 16 % | 4,5 % [3,0 ; 6,3] | +0,09 |
| 4 | 22 % | 6,0 % [4,1 ; 8,0] | +0,26 |

- **Le gain est plus net quand une station ferme** : jusqu'à 13 % d'exposition évitée avec λ = 4. Les reports se concentrent alors sur quelques lignes, et l'itinéraire calme les contourne.
- **Pourquoi le gain reste modeste.** Le réseau est dense, mais deux itinéraires concurrents traversent souvent des stations de même fréquentation. L'indice étant calculé par station, il ne distingue pas un train bondé d'un train vide sur une même ligne.
- Un écart légèrement négatif en minutes est normal. L'itinéraire « plus rapide » minimise le coût, qui inclut une pénalité de 2 minutes par correspondance. Il peut donc durer un peu plus longtemps qu'un itinéraire qui a plus de correspondances.

## Limites

- **La prévision d'affluence ignore la perturbation elle-même.** Les voyageurs qui se reportent sur les lignes de rechange ne sont pas modélisés, si bien que l'exposition évitée est un majorant.
- **L'affluence est mesurée par les entrées en station**, pas par la charge à bord.
- **Les coefficients des effets** (ralenti × 1,5, etc.) sont des hypothèses. Le temps de présence des messages, entre première et dernière collecte, permettra de les relier à des durées observées.
- **Le graphe ne contient que le métro.** L'élargir au RER et au tramway est la suite naturelle, et le GTFS le permet.

## Pour l'agent

Ces résultats orientent la façon de conseiller :
1. dire d'abord si l'itinéraire habituel est **coupé**, puisque c'est le gain principal ;
2. proposer l'alternative calme **seulement quand l'écart d'affluence est net**, en donnant son coût en minutes ;
3. dire clairement **quand le métro seul ne suffit pas**.

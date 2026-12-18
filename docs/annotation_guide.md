# Guide d'annotation des messages info trafic

*Version 1.5. Toute modification des règles est notée dans le journal en fin de document.*

Ce guide fixe la façon d'annoter les messages info trafic PRIM. Les annotations servent à deux choses :

1. **Évaluer** les trois approches d'extraction (règles, CamemBERT, LLM). Le jeu de test est annoté entièrement à la main.
2. **Entraîner** CamemBERT, à partir d'un jeu d'entraînement pré-annoté par le LLM puis corrigé à la main.

Une règle floue produit des annotations incohérentes, et toute incohérence du jeu de test se retrouve dans les scores. Le guide est donc écrit avant toute annotation. En cas de doute pendant l'annotation, appliquer le guide, noter le cas dans le champ `notes`, puis trancher en mettant le guide à jour.

**Principe général : annoter ce qui est écrit, pas ce qu'on devine.** Le texte est normalisé (dates complétées par l'année, heures au format 24 h), mais on n'ajoute jamais une information que le message ne donne pas.

---

## 1. Ce qu'on extrait

Chaque message est transformé en un enregistrement `DisruptionInfo` :

```json
{
  "impacts": [
    {"effect": "disrupted", "scope": "segment",
     "from": "La Fourche", "to": "Asnières - Gennevilliers - Les Courtilles",
     "station": null, "via": [], "direction": null}
  ],
  "cause": "operations",
  "incident_at": "Asnières - Gennevilliers - Les Courtilles",
  "dates": {"start": null, "end": null, "excluded": [], "open_ended": false},
  "time_window": {"days": "unspecified", "part_of_day": "unspecified",
                  "start": null, "end": null, "except_holidays": false},
  "resumption": null,
  "replacement_bus": {"present": false, "segments": []},
  "alternatives": [],
  "crowding_warning": false
}
```

Un message peut décrire **plusieurs impacts** : une interruption sur un tronçon et un trafic allégé sur un autre, ou deux branches d'une même ligne. C'est pourquoi `impacts` est une liste.

| Champ | Contenu | Évaluation |
|---|---|---|
| `impacts[].effect` | Effet sur le service (§3.1) | principal |
| `impacts[].scope` | `whole_line`, `segment` ou `station` | principal |
| `impacts[].from`, `to` | Bornes du tronçon, telles qu'écrites | principal |
| `impacts[].station` | Station ou arrêt touché, pour `scope = station` | principal |
| `impacts[].via`, `direction` | Gares « via » (liste), sens concerné | secondaire |
| `cause` | Catégorie de cause (§3.2) | principal |
| `incident_at` | Lieu de l'incident, **distinct du tronçon touché** | secondaire |
| `dates` | Début, fin, dates exclues, durée indéterminée | principal (début, fin) |
| `time_window` | Jours, moment de la journée, heures, hors jours fériés | principal (jours, heures) |
| `resumption` | Reprise estimée | secondaire |
| `replacement_bus` | Présence et tronçons du bus de remplacement | principal (présence) |
| `alternatives` | Lignes de report conseillées | secondaire |
| `crowding_warning` | Le message annonce un risque d'affluence | secondaire |

Les champs *principaux* entrent dans le score global de chaque approche. Les champs *secondaires* sont mesurés à part.

Les noms de stations sont gardés **tels qu'écrits** dans l'annotation (« St-Quentin en Y. »). Leur rattachement à une station GTFS est vérifié séparément, lors de la relecture (§5, étape 3).

---

## 2. Unité et outil d'annotation

- **Unité** : un message distinct, c'est-à-dire un couple (titre, texte). Les messages au texte identique sont dédoublonnés avant l'échantillonnage.
- **Outil** : Label Studio, lancé en local. La configuration est en annexe A.
- **Ce qu'on annote** :
  - les **segments de texte** (§4) dans le **corps du message uniquement** ;
  - les **choix** (cause, jours, indicateurs) au niveau du message ;
  - l'**effet** de chaque impact, sur le segment qui l'ancre.
- **Le titre** est affiché pour le contexte. On ne l'annote pas, sauf si le corps omet une information. Dans ce cas, l'information du titre est reportée dans les choix et signalée dans `notes`. Exemple : un titre « Arrêt non desservi » et un corps qui ne dit que « en raison de travaux ».

---

## 3. Catégories

### 3.1 Effet (`effect`)

Un seul effet par impact. Si plusieurs formulations portent sur le **même lieu**, retenir la plus forte, dans l'ordre suivant :
`interrupted` > `not_served` > `reduced_service` > `train_held` > `slowed` > `disrupted` > `diverted` > `access_closed`.

| Valeur | Formulations typiques | Remarque |
|---|---|---|
| `interrupted` | « trafic interrompu », « pas de trafic », « ligne fermée » | |
| `not_served` | « l'arrêt n'est pas desservi », « gare non desservie », « station fermée », « les trains ne marqueront pas l'arrêt », « les arrêts situés entre X et Y ne sont plus desservis » | Station ou tronçon sans arrêt, mais les trains peuvent passer |
| `reduced_service` | « trafic allégé », « moins de trains », « trains supprimés », « fréquence modifiée » | |
| `train_held` | « un train stationne », « des trains stationnent » | Incident ponctuel en cours |
| `slowed` | « vitesse réduite », « trafic ralenti » | |
| `disrupted` | « trafic perturbé », « très perturbé », « fortement perturbé », « le trafic reprend progressivement », « reprend mais reste perturbé » | « très » ne change pas la catégorie ; un trafic qui reprend reste perturbé tant que le message est publié |
| `diverted` | « la ligne est déviée » (bus), sans arrêt cité | Si des arrêts non desservis sont cités, c'est `not_served` |
| `access_closed` | « accès fermé », « sortie fermée », « escalier fermé » | La station reste desservie |

Un message **sans impact sur le service** (animation en station, présentation du bus de soirée, arrêt de bus déplacé de quelques mètres) a une liste `impacts` **vide**. Un risque de forte affluence n'est pas un impact. On coche alors `crowding_warning`.

### 3.2 Cause (`cause`)

Une seule cause par message : celle qui est donnée dans le texte. Les formules « en raison de », « en répercussion de », « motif : » et « raison : » l'introduisent.

| Valeur | Exemples rencontrés |
|---|---|
| `works` | travaux, travaux de modernisation, de rénovation, travaux sur le réseau ferré, Grand Paris Express |
| `technical` | panne de signalisation, incident technique, panne de portes de train, métro en panne, train immobilisé aux ateliers |
| `operations` | incident d'exploitation, ajustement de l'intervalle entre les trains, manœuvre de train retardée, intervention du conducteur ou de nos agents, conditions de desserte non réunies |
| `passenger` | malaise voyageur, signal d'alarme abusif, personnes sur les voies, gêne à la fermeture des portes |
| `security` | colis suspect, bagage oublié, intervention des forces de l'ordre, mesures de sécurité demandées par la Préfecture de Police |
| `strike` | grève, mouvement social |
| `weather` | intempéries, neige, inondation, chaleur |
| `event` | manifestation, événement sportif ou culturel |
| `external` | incident sur la voie publique, accident de la circulation |
| `unspecified` | aucune cause donnée, ou « incident » sans précision |

Cas limites :
- « **gêne** à la fermeture des portes » → `passenger`, car ce sont des voyageurs qui gênent la fermeture. « **Panne** de portes » → `technical`.
- « Raison : incident » sans autre mot → `unspecified`.
- « en répercussion de » : la cause se trouve ailleurs, parfois sur une autre ligne. On annote la cause normalement, et le lieu cité éventuellement comme `INCIDENT_AT`.

### 3.3 Fenêtre temporelle (`time_window`)

| Champ | Valeurs | Règle |
|---|---|---|
| `days` | `all`, `weekdays`, `weekend`, `unspecified` | Seulement si c'est écrit : « en semaine », « la semaine », « sauf samedi, dimanche » → `weekdays` ; « le week-end » → `weekend` ; « tous les jours » → `all`. Une simple plage « du lundi 14 au vendredi 18 » donne `unspecified`. |
| `part_of_day` | `daytime`, `evening`, `night`, `unspecified` | « les soirées », « de soirée » → `evening` ; « la nuit » → `night` ; « en journée » → `daytime` ; « toute la journée » → `unspecified` (toute la journée n'est pas une partie de la journée). Indépendant des heures : on remplit les deux si les deux sont écrits. |
| `except_holidays` | booléen | Vrai pour « sauf fête », « sauf jours fériés ». |
| `start`, `end` | heures | Issues des segments `START_TIME` et `END_TIME` (§4). |

---

## 4. Segments de texte (labels)

Chaque segment couvre **l'expression minimale** : pas de déterminant ni de préposition (« entre », « à », « vers »), ni de ponctuation finale. **Seule exception : `WHOLE_LINE` commence par « sur »** : [sur toute la ligne], [sur l'ensemble de la ligne], [sur le reste de la ligne]. Le nom de la ligne employé comme sujet (« la ligne T12 est retardée ») n'est pas un segment `WHOLE_LINE`.

| Label | Ce qu'il couvre | Exemple (segment entre crochets) |
|---|---|---|
| `WHOLE_LINE` | la mention de toute la ligne | perturbé [sur toute la ligne] |
| `FROM` | première borne d'un tronçon touché | entre [La Fourche] et … |
| `TO` | seconde borne d'un tronçon touché | … et [Asnières - Gennevilliers - Les Courtilles] |
| `STATION` | station ou arrêt touché seul | l'arrêt n'est pas desservi à [République] |
| `VIA` | précision « via » d'un tronçon | via [Évry - Courcouronnes] |
| `DIRECTION` | sens concerné | vers [Château de Vincennes] ; en direction de [La Défense] |
| `INCIDENT_AT` | lieu précis de l'incident (cause) ; une zone vague (« dans le secteur de X ») ne s'annote pas | panne de signalisation à [Gare de l'Est] |
| `BUS_FROM`, `BUS_TO` | bornes du bus de remplacement | bus de remplacement entre [Les Courtilles] et [Porte de Clichy] |
| `START_DATE`, `END_DATE` | dates de début et de fin | du lundi [14] au vendredi [18 décembre] |
| `EXCLUDED_DATE` | date exclue de la période | sauf le [14], [21/11] et le [22/11] |
| `START_TIME`, `END_TIME` | heures de début et de fin | à partir de [22:00] ; jusqu'à [12:00] ; entre [20h45] et [22h45] |
| `RESUMPTION` | reprise estimée | Reprise estimée : [21h30] |
| `ALTERNATIVE` | lignes de report conseillées, en un seul segment | Report : [Bus de ville 169 et 171] |

**L'effet est porté par le segment d'ancrage** de chaque impact : `WHOLE_LINE`, `FROM` ou `STATION`. Quand ce segment est sélectionné, Label Studio affiche le choix de l'effet. Label Studio ne peut pas le rendre obligatoire pour ces seuls segments : un choix obligatoire « par région » serait exigé sur tous les segments. C'est donc la conversion de l'export qui signale chaque segment d'ancrage resté sans effet.

### Règles d'assemblage des impacts

La conversion vers `DisruptionInfo` est automatique et suit l'ordre de lecture :

1. Un `FROM` s'associe au `TO` qui le suit.
2. Un `TO` qui n'a pas de nouveau `FROM` devant lui **réutilise le dernier `FROM`**. C'est le cas des branches (exemple 4).
3. `VIA` et `DIRECTION` se rattachent à l'impact qui les précède.
4. `X <> Y` s'annote comme « entre X et Y ».
5. « de X vers Y » (« interrompu de Saint-Germain-en-Laye vers Rueil-Malmaison ») : X est `FROM`, Y est `TO`, sans `DIRECTION`. Le sens unique est perdu ; c'est une limite assumée : l'itinéraire bloque alors les deux sens, ce qui est prudent.

### Règles sur les noms

- Un nom de station se prend **en entier**, tirets et espaces compris : [Asnières - Gennevilliers - Les Courtilles] forme un seul segment. On ne coupe jamais sur « - ».
- On garde les abréviations telles qu'écrites : [St-Quentin en Y.], [Montigny B.], [Moret Veneux les S.]. Le rattachement s'en charge.
- « Paris » fait partie du nom quand il est écrit : [Paris Gare de Lyon].

### Règles sur les dates et les heures

- Dans un segment de date, le **jour de la semaine est exclu** : « du lundi [14] au vendredi [18 décembre] ». Le mois et l'année sont inclus quand ils sont collés au jour.
- Une date seule (« Le [13 décembre], … ») est un `START_DATE`. La conversion lui donne la même fin (un seul jour).
- « Jusqu'au [23 avril 2027] inclus » est un `END_DATE` sans début : la perturbation est déjà en cours.
- « Jusqu'à nouvel ordre » et « jusqu'à la fin des travaux » ne sont pas des segments. On coche l'indicateur `open_ended`.
- Les heures « 21h45 », « 21:45 » et « 21 h 45 » s'annotent telles qu'écrites et sont converties en 21:45. Une heure après minuit (« 00h05 », « 03h30 ») appartient à la journée de service de la veille.

---

## 5. Déroulement

1. **Annotation dans Label Studio**, dans deux projets séparés :
   - **jeu de test** : `test_tasks.json` est importé **sans aucune suggestion** et annoté entièrement à la main ;
   - **jeu d'entraînement** : `train_tasks_preannotated.json` (produit par `make preannotate`) est importé avec les suggestions du LLM, et chacune est vérifiée et corrigée.
2. **Conversion** : l'export JSON de Label Studio est converti en annotations (segments et choix), puis en impacts selon les règles d'assemblage (§4). Les dates et les heures sont comparées telles qu'écrites, après normalisation : compléter l'année n'est pas nécessaire pour comparer les approches. L'export du jeu de test est enregistré dans `data/annotation/test_annotated.json`, puis `make eval-nlp` compare les approches.
3. **Relecture (jeu de test uniquement)** : l'enregistrement converti est relu à côté du texte. Le rattachement proposé pour chaque nom de station (identifiant GTFS) est validé ou corrigé. Cette relecture produit la référence du rattachement.
4. **Gel du jeu de test** : la liste de ses identifiants et l'empreinte du fichier de référence sont versionnées. Plus rien n'y change ensuite, sauf correction d'une erreur avérée, qui est tracée dans le journal.

---

## 6. Cas difficiles (tirés du corpus réel)

**Exemple 1 : le lieu de l'incident n'est pas le tronçon touché.**
> Le trafic est perturbé [sur toute la ligne]`WHOLE_LINE` en raison d'un incident technique à [Censier - Daubenton]`INCIDENT_AT` .

Un seul impact, `whole_line` / `disrupted`. Censier - Daubenton est le lieu de la cause, pas un impact. Même logique pour « entre Asnières - Gennevilliers - Les Courtilles et La Fourche en répercussion d'un signal d'alarme abusif d'un voyageur à Brochant » : l'impact est le tronçon, et Brochant est `INCIDENT_AT`.

**Exemple 2 : le bus de remplacement ne délimite pas l'interruption.**
> Le [27 décembre]`START_DATE` jusqu'à [12:00]`END_TIME`, le trafic sera interrompu [sur toute la ligne]`WHOLE_LINE` en raison de travaux de modernisation. Bus de remplacement entre [Les Courtilles]`BUS_FROM` et [Porte de Clichy]`BUS_TO`

La ligne entière est interrompue (`whole_line` / `interrupted`). Le bus ne couvre qu'une partie : ses bornes vont dans `replacement_bus.segments`, jamais dans `impacts`.

**Exemple 3 : un train qui stationne, avec un sens.**
> Un train stationne à [Pont de Neuilly]`STATION` vers [Château de Vincennes]`DIRECTION` en raison d'une gêne à la fermeture des portes d'un train .

Impact `station` / `train_held`, direction Château de Vincennes, cause `passenger`.

**Exemple 4 : des branches qui partagent une borne.**
> Le trafic est interrompu entre [Javel]`FROM` et [Versailles Château]`TO` / [St-Quentin en Yvelines]`TO`

Deux impacts `interrupted` : Javel → Versailles Château et Javel → St-Quentin en Yvelines (règle d'assemblage 2).

**Exemple 5 : un second effet sur un autre tronçon.**
> Le trafic est interrompu entre [Juvisy]`FROM` et [Corbeil-Essonnes]`TO` via [Évry - Courcouronnes]`VIA` et via [Ris-Orangis]`VIA`. Le trafic est également allégé entre [Juvisy]`FROM` et [Paris gare de Lyon]`TO`.

Deux impacts : `interrupted` (avec les deux `via`), puis `reduced_service`. Ancrer « allégé » sur son propre `FROM`.

**Exemple 6 : les derniers départs ne sont pas une heure de début.**
> Période : les soirées. Dates : du mardi [1er]`START_DATE` au vendredi [18 décembre]`END_DATE` (sauf samedi, dimanche). Le trafic est interrompu entre [Dourdan]`FROM` et [Paris Austerlitz]`TO`: - Dernier départ de Dourdan 21h07 - Dernier départ de Paris Austerlitz à 21h17 A partir de 21h45, les trains au départ de Paris Austerlitz sont terminus Brétigny.

- `part_of_day = evening`, `days = weekdays`.
- **Aucun** `START_TIME` : les « derniers départs » sont des horaires de trains, pas le début de la perturbation.
- La phrase « terminus Brétigny » reformule l'interruption du point de vue des trains. Elle n'ajoute pas d'impact, et 21h45 n'est pas annoté.
- Les codes de missions (GOPI, POGI, PIBU…) ne sont jamais annotés.

**Exemple 7 : une période avec des exclusions.**
> Période : à partir de [22h45]`START_TIME` Dates : le week-end du [26/09]`START_DATE` au [6/12]`END_DATE` sauf le [14]`EXCLUDED_DATE`, [21/11]`EXCLUDED_DATE` et le [22/11]`EXCLUDED_DATE`.

`days = weekend`. Le « 14 » sans mois prend le mois de la date exclue suivante (novembre).

**Exemple 8 : en-têtes d'axe et puces.**
> Axe Paris Saint-Lazare <> Maisons-Laffitte : - Trafic interrompu entre [Sartrouville]`FROM` <> [Maisons-Laffitte]`TO`. - La gare de [Nanterre Université]`STATION` n'est pas desservie. Axe [Paris Saint-Lazare]`FROM` <> [Nanterre Université]`TO` : - Moins de trains …

- Un en-tête « Axe X <> Y » ne s'annote que si aucun tronçon plus précis ne suit pour l'effet concerné.
- Le premier en-tête est suivi d'un tronçon précis : il n'est pas annoté.
- Le second ne l'est pas : c'est lui qui porte l'impact `reduced_service`.

**Exemple 9 : messages de bus.**
> La ligne 153 est déviée : les arrêts situés entre [Monmousseau - Renelle]`FROM` et [Hôpital Delafontaine]`TO` ne sont plus desservis en direction de [Porte de la Chapelle]`DIRECTION`. Reprise estimée : [21h30]`RESUMPTION`. Raison : incident.

Un impact `segment` / `not_served`, et non `diverted`, car les arrêts sont cités. Cause `unspecified`.

**Exemple 10 : un tronçon interrompu dans une ligne perturbée.**
> Trafic interrompu entre [Châtillon]`FROM` et [Pte de Vanves]`TO` et perturbé [sur le reste de la ligne]`WHOLE_LINE` en raison d'une panne signalisation à [Châtillon]`INCIDENT_AT`. Reprise estimée : [06:30]`RESUMPTION`. Veuillez emprunter des itinéraires alternatifs et vous rapprocher des agents RATP.

Deux impacts : `segment` / `interrupted`, puis `whole_line` / `disrupted`. « Sur le reste de la ligne » s'annote `WHOLE_LINE` : l'itinéraire retient l'effet le plus fort là où les deux se recouvrent.

**Exemple 11 : accès fermés et arrêt supprimé.**
> Le [3 décembre]`START_DATE` à partir de [08:30]`START_TIME`, les accès à la station [Champs-Elysées – Clémenceau]`STATION` seront fermés, les trains ne marqueront pas l'arrêt en raison de mesures de sécurité demandées par la Préfecture de Police

Un seul impact `station` / `not_served` : « accès fermés » et « ne marqueront pas l'arrêt » portent sur le même lieu, et on retient l'effet le plus fort (§3.1). Cause `security`.

**Exemple 12 : pas d'impact sur le service.**
> Risque de forte affluence à bord des trains suivants en raison d'une modification de composition …

`impacts = []`, `crowding_warning = true`, cause `technical` (« train immobilisé aux ateliers de maintenance »).

---

## 7. Constitution du corpus et découpage

- **Source** : messages collectés dans la base (table `disruptions`), tous modes confondus, dédoublonnés sur le texte.
- **Gabarits** : beaucoup de messages sont produits à partir du même modèle et ne diffèrent que par la date ou la station. Par exemple, sept messages de la ligne 12 disent « Le N janvier à partir de 22:00, le trafic sera interrompu sur toute la ligne ». Chaque message reçoit une **clé de gabarit** : texte en minuscules, chiffres et noms de mois masqués. **Un gabarit est entièrement en entraînement ou entièrement en test**, jamais dans les deux. Sinon, une approche qui a appris le gabarit serait récompensée à tort.
- **Jeu de test, environ 60 messages, annotés à la main uniquement** :
  - au moins 25 messages de métro ;
  - au moins 25 RER et Transilien ;
  - au plus 10 tramway ;
  - au plus 2 messages par gabarit.

  **Tirage équilibré par effet** : à l'intérieur de chaque mode, les gabarits sont pris à tour de rôle dans chaque famille d'effet. La famille est lue sur le libellé court de PRIM (« Trafic interrompu », « Train stationne »…), jamais sur le texte. Sans cet équilibrage, « train stationne » (la moitié des messages de métro) écrasait les interruptions : le premier tirage ne comptait qu'une interruption sur 25 messages de métro. Conséquence : les scores du jeu de test mesurent la qualité **par type d'effet**, pas la qualité moyenne sur le flux réel, où les arrêts de train dominent. Les deux sont présentés, le second en pondérant chaque famille par sa fréquence dans le corpus.

  Le tirage a été fait le 06/12/2026 (`make annotation-corpus`, graine 13), sur 3 517 messages distincts collectés en six jours, dont 423 de métro. `data/annotation/split.csv` est versionné et ne change plus.
- **Jeu d'entraînement, environ 140 messages** : tous modes, avec au plus 40 % de bus. Ils sont pré-annotés par le LLM puis corrigés à la main. Chaque annotation porte sa provenance (`human` ou `llm_corrected`).
- **Étanchéité** : le jeu de test est tiré et gelé **avant** l'écriture des règles et des prompts. Les règles et les prompts sont mis au point sur le jeu d'entraînement uniquement.
- **Règle des dates** : l'année manquante est celle qui place la date au plus près de la date de première collecte, en privilégiant une période en cours ou à venir. Exemple : « 13 décembre » collecté le 30/11/2026 donne le 13/12/2026, et « du 26/09 au 6/12 » donne la période 26/09/2026 → 06/12/2026.

---

## 8. Contrôle qualité

- **Accord avec soi-même** : 20 messages du jeu de test sont ré-annotés à l'aveugle au moins une semaine après la première passe. On mesure :
  - le kappa de Cohen pour `cause`, `effect` et `days` ;
  - la concordance exacte pour les segments.

  Sous 0,8 pour un champ, la règle de ce champ est précisée dans ce guide, puis le champ est ré-annoté sur tout le jeu de test.
- **Le LLM ne note jamais ses propres sorties** : aucune pré-annotation LLM dans le jeu de test.
- **Journal** : chaque changement de règle est daté ci-dessous, avec les messages ré-annotés en conséquence.

---

## Annexe A : configuration Label Studio

```xml
<View>
  <Header value="$title"/>
  <Text name="message" value="$message" granularity="word"/>

  <Labels name="span" toName="message">
    <Label value="WHOLE_LINE" background="#257de0"/>
    <Label value="FROM" background="#257de0"/>
    <Label value="TO" background="#257de0"/>
    <Label value="STATION" background="#257de0"/>
    <Label value="VIA" background="#8fb8ea"/>
    <Label value="DIRECTION" background="#8fb8ea"/>
    <Label value="INCIDENT_AT" background="#f47230"/>
    <Label value="BUS_FROM" background="#00b894"/>
    <Label value="BUS_TO" background="#00b894"/>
    <Label value="START_DATE" background="#f2a600"/>
    <Label value="END_DATE" background="#f2a600"/>
    <Label value="EXCLUDED_DATE" background="#f2a600"/>
    <Label value="START_TIME" background="#ee7fac"/>
    <Label value="END_TIME" background="#ee7fac"/>
    <Label value="RESUMPTION" background="#ee7fac"/>
    <Label value="ALTERNATIVE" background="#b0b0b0"/>
  </Labels>

  <View visibleWhen="region-selected" whenTagName="span" whenLabelValue="WHOLE_LINE,FROM,STATION">
    <Header value="Effet de cet impact"/>
    <Choices name="effect" toName="message" perRegion="true" choice="single">
      <Choice value="interrupted"/>
      <Choice value="not_served"/>
      <Choice value="reduced_service"/>
      <Choice value="train_held"/>
      <Choice value="slowed"/>
      <Choice value="disrupted"/>
      <Choice value="diverted"/>
      <Choice value="access_closed"/>
    </Choices>
  </View>

  <Header value="Cause"/>
  <Choices name="cause" toName="message" choice="single" required="true">
    <Choice value="works"/>
    <Choice value="technical"/>
    <Choice value="operations"/>
    <Choice value="passenger"/>
    <Choice value="security"/>
    <Choice value="strike"/>
    <Choice value="weather"/>
    <Choice value="event"/>
    <Choice value="external"/>
    <Choice value="unspecified"/>
  </Choices>

  <Header value="Jours"/>
  <Choices name="days" toName="message" choice="single" required="true">
    <Choice value="unspecified"/>
    <Choice value="all"/>
    <Choice value="weekdays"/>
    <Choice value="weekend"/>
  </Choices>

  <Header value="Moment de la journée"/>
  <Choices name="part_of_day" toName="message" choice="single" required="true">
    <Choice value="unspecified"/>
    <Choice value="daytime"/>
    <Choice value="evening"/>
    <Choice value="night"/>
  </Choices>

  <Header value="Indicateurs"/>
  <Choices name="flags" toName="message" choice="multiple">
    <Choice value="except_holidays"/>
    <Choice value="open_ended"/>
    <Choice value="replacement_bus"/>
    <Choice value="crowding_warning"/>
  </Choices>

  <TextArea name="notes" toName="message" placeholder="Doute, information prise dans le titre…" rows="2"/>
</View>
```

## Journal des modifications

| Date | Version | Changement |
|---|---|---|
| 2026-11-30 | 1.0 | Première version, écrite à partir des 864 messages de la première collecte |
| 2026-12-06 | 1.1 | Formulations du métro relevées sur 423 messages distincts : trafic qui reprend, « reste de la ligne », « de X vers Y », arrêt non marqué, causes complétées ; exemples 10 et 11 |
| 2026-12-06 | 1.2 | Tirage du jeu de test équilibré par famille d'effet ; découpage gelé |
| 2026-12-13 | 1.3 | Déroulement précisé : deux projets Label Studio (test sans suggestion, entraînement pré-annoté), conversion et évaluation outillées |
| 2026-12-13 | 1.4 | Annexe A : l'effet n'est plus « obligatoire » dans Label Studio, qui l'exigeait sur tous les segments ; l'absence d'effet sur un ancrage est signalée à la conversion |
| 2026-12-18 | 1.5 | Règles écrites explicitement : `WHOLE_LINE` commence par « sur », et la ligne employée comme sujet n'est pas un segment (§4) ; « dans le secteur de X » n'est pas un `INCIDENT_AT` (§4) ; « toute la journée » donne `part_of_day = unspecified` (§3.3). Référence de test : relecture de cohérence avec le guide, faite avec un assistant de programmation IA ; 27 corrections sur 20 messages (causes §3.2 et exemple 12, effet de l'exemple 11, « de X vers Y » selon la règle d'assemblage 5, une heure étiquetée comme date, une direction étiquetée comme lieu d'incident, deux bornes de `WHOLE_LINE`, un lieu d'incident manquant, un lieu d'incident « dans le secteur de » retiré, une partie de journée, deux effets posés hors ancrage). Les deux bornes de `WHOLE_LINE` avaient été repérées lors de la première évaluation ; les autres corrections découlent des règles du guide. Les mêmes règles ont été appliquées au jeu d'entraînement. Les exports d'origine sont conservés (`*_annotated.original.json`), ainsi que les résultats de la première évaluation |

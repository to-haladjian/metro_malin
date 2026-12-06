# Déploiement de l'interface (Streamlit Community Cloud, gratuit)

L'interface tourne en un seul processus. Elle lit les tables versionnées dans `data/serving/`, et les perturbations en direct dans la base Supabase alimentée par le collecteur.

## Préparer les données

Après une mise à jour des données (nouveau trimestre de validations, nouveau GTFS) :

```bash
make data && make graph && make eval-forecast && make forecast && make bundle
```

`make bundle` copie les tables utiles dans `data/serving/` (environ 1,4 Mo) et écrit `manifest.json`. On committe ensuite `data/serving/`. La commande refuse un lot de plus de 5 Mo, pour ne pas alourdir le dépôt.

## Créer l'application

1. Sur share.streamlit.io, se connecter avec le compte GitHub du dépôt, puis **Create app**.
2. Choisir le dépôt `metro_malin`, la branche à déployer (de préférence `main`), et le fichier `streamlit_app.py`.
3. Dans **Advanced settings** :
   - choisir Python 3.12 ;
   - coller dans **Secrets** le contenu de `.streamlit/secrets.toml.example` après l'avoir rempli :
     - `GEMINI_API_KEY` pour l'assistant ;
     - `DATABASE_URL`, l'URI Supabase « Transaction pooler » (port 6543), pour les perturbations en direct.
4. Les dépendances sont lues dans `requirements.txt` : le projet avec ses seules dépendances d'interface, installé en moins d'une minute.

## Comportement sans clé

- **Sans `GEMINI_API_KEY`**, la page Assistant indique qu'il n'est pas configuré. Les autres pages fonctionnent.
- **Sans `DATABASE_URL`**, la page Perturbations indique que le flux n'est pas configuré, et les itinéraires ignorent les perturbations en direct.

## Points d'attention

- **Quota de l'assistant.** L'offre gratuite de Gemini permet 500 requêtes par jour. L'interface limite chaque session à 10 questions, mais une application publique peut épuiser ce quota. Il vaut mieux partager le lien avec des personnes identifiées (mentor, jury) qu'en public.
- **Données personnelles.** Les questions posées à l'assistant sont transmises à Google, qui peut s'en servir sur l'offre gratuite. L'interface le signale.
- **Mise en veille.** Streamlit Community Cloud met en veille une application inutilisée pendant plusieurs jours. Le premier visiteur la réveille en une minute environ.

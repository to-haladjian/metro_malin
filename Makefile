# Replays each stage of the project. `make help` lists the targets.

PY := .venv/bin/python

.DEFAULT_GOAL := help
.PHONY: help setup lint test test-cov check-sources collect capture-sample data data-refresh notebooks graph eval-forecast forecast replay mlflow-ui api eval-agent eval-agent-resume app bundle docker-build docker-run annotation-corpus preannotate eval-nlp extract-messages

help:  ## List the targets
	@grep -E '^[a-z][a-z-]*:.*## ' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*## "} {printf "  make %-16s %s\n", $$1, $$2}'

setup:  ## Create the virtual environment and install the project with every extra
	uv venv
	uv pip install -e ".[collect,data,graph,forecast,tracking,api,agent,ui,nlp,notebook,dev]"

lint:  ## Check the code with ruff
	$(PY) -m ruff check .

test:  ## Run the tests (no PRIM token or database needed)
	$(PY) -m pytest -q

test-cov:  ## Tests + coverage, fails below 85%
	$(PY) -m pytest -q --cov --cov-report=term-missing --cov-fail-under=85

# ---------------------------------------------------------------------------
# Sources and traffic-info collection
# ---------------------------------------------------------------------------

check-sources:  ## Check that every data source responds (read-only)
	$(PY) scripts/check_sources.py

collect:  ## One collection of PRIM traffic messages into the database (PRIM_API_KEY, DATABASE_URL)
	$(PY) scripts/collect_disruptions.py

capture-sample:  ## Save a real (trimmed) PRIM response as a test fixture
	$(PY) scripts/capture_sample.py

# ---------------------------------------------------------------------------
# Ridership dataset and exploration
# ---------------------------------------------------------------------------

data:  ## Build data/processed/ (downloads missing raw files first, ~2 min the first time)
	$(PY) -m metro_malin.data.build

data-refresh:  ## Same, downloading every source again (new quarter, new GTFS)
	$(PY) -m metro_malin.data.build --refresh

graph:  ## Build the metro graph tables (edges, train intervals) from the GTFS (needs `make data`)
	$(PY) -m metro_malin.graph.build

eval-forecast:  ## Chronological evaluation of the entries forecast vs baselines -> reports/forecast_evaluation.json
	$(PY) -m metro_malin.forecast.evaluate

forecast:  ## Train on all history, forecast the next year and the usual peaks (needs `make eval-forecast`)
	$(PY) -m metro_malin.forecast.predict

replay:  ## Replay collected disruptions: usual vs fastest vs crowd-aware routes (needs `make forecast`, DATABASE_URL)
	$(PY) -m metro_malin.graph.replay

mlflow-ui:  ## Browse the tracked runs (evaluation, production forecast, replay) on http://127.0.0.1:5000
	$(PY) -m mlflow ui --backend-store-uri sqlite:///mlflow.db --port 5000

api:  ## Serve the API on http://127.0.0.1:8000 (docs at /docs; needs `make graph`, optionally `make forecast`)
	$(PY) -m uvicorn metro_malin.api.app:app --reload --port 8000

eval-agent:  ## Evaluate the assistant on data/agent_eval/cases.jsonl (GEMINI_API_KEY; ~15 min on the free tier)
	$(PY) -m metro_malin.agent.evaluate

eval-agent-resume:  ## Finish an interrupted agent evaluation (daily quota), keeping the cases already answered
	$(PY) -m metro_malin.agent.evaluate --resume

app:  ## Open the interface on http://localhost:8501 (needs `make graph`, better with `make forecast`)
	$(PY) -m streamlit run streamlit_app.py

bundle:  ## Copy the tables the API and interface need into data/serving/ (versioned, for deployment)
	$(PY) -m metro_malin.serving

docker-build:  ## Build the API image (uses data/serving/)
	docker build -t metro-malin-api .

docker-run:  ## Run the API image on http://localhost:8000 with the keys of .env
	docker run --rm -p 8000:8000 --env-file .env metro-malin-api

notebooks:  ## Re-execute the notebooks in place (needs `make data`)
	cd notebooks && for nb in *.ipynb; do \
		../$(PY) -m jupyter nbconvert --execute --to notebook --inplace "$$nb" || exit 1; \
	done

# ---------------------------------------------------------------------------
# Traffic-message understanding
# ---------------------------------------------------------------------------

annotation-corpus:  ## Draw the annotation train/test split from the collected messages (once: test is frozen)
	$(PY) -m metro_malin.nlp.corpus

preannotate:  ## LLM suggestions for the training tasks, to correct in Label Studio (never the test set)
	$(PY) -m metro_malin.nlp.preannotate

eval-nlp:  ## Compare rules and LLM extraction on the hand-annotated test set (Label Studio export)
	$(PY) -m metro_malin.nlp.evaluate

extract-messages:  ## LLM extraction of the metro messages seen in the last 24 h, stored for routing (budget 60)
	$(PY) scripts/extract_messages.py --since-hours 24 --budget 60

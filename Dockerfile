# API image of Métro Malin: FastAPI served by uvicorn, on the versioned serving tables.
#   docker build -t metro-malin-api .
#   docker run -p 8000:8000 --env-file .env metro-malin-api      # then http://localhost:8000/docs
# Keys (all optional): DATABASE_URL for live disruptions, GEMINI_API_KEY and API_KEY for /agent/ask.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    METRO_MALIN_DATA_DIR=/app/data/serving

WORKDIR /app

# Dependencies first, so that a code change does not reinstall them.
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install ".[collect,graph,api,agent]"

COPY data/serving ./data/serving

RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

CMD ["uvicorn", "metro_malin.api.app:app", "--host", "0.0.0.0", "--port", "8000"]

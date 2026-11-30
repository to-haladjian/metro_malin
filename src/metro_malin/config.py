"""Configuration: data source URLs and secrets read from the environment (.env)."""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"

# PRIM (Île-de-France Mobilités): "Messages Info Trafic – requête globale" API.
# Any PRIM token gives access to it; no per-API subscription is needed.
PRIM_BASE_URL = "https://prim.iledefrance-mobilites.fr/marketplace"
PRIM_DISRUPTIONS_PATH = "/disruptions_bulk/disruptions/v2"
HTTP_TIMEOUT_S = 30.0

# IDFM open data portal (Opendatasoft Explore API v2.1, no account needed).
IDFM_CATALOG_URL = "https://data.iledefrance-mobilites.fr/api/explore/v2.1/catalog/datasets"
# Open IDFM GTFS feed, listed on transport.data.gouv.fr (the IDFM portal copy requires a login).
IDFM_GTFS_URL = "https://eu.ftp.opendatasoft.com/stif/GTFS/IDFM-gtfs.zip"
OPEN_METEO_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
PARIS_LAT, PARIS_LON = 48.8566, 2.3522
# School holidays (Ministry of Education open data, Opendatasoft Explore API v2.1).
SCHOOL_HOLIDAYS_URL = (
    "https://data.education.gouv.fr/api/explore/v2.1/catalog/datasets/fr-en-calendrier-scolaire/records"
)

# Ridership history: yearly archives kept for training. 2020-2021 (COVID) are left out on
# purpose; 2019 is kept as the pre-COVID reference. The four rolling quarterly datasets add
# the months not yet archived.
VALIDATION_ARCHIVE_YEARS = (2019, 2022, 2023, 2024, 2025)
VALIDATION_QUARTERS = ("1er", "2eme", "3eme", "4eme")
DAILY_VALIDATIONS_DATASET = "validations-reseau-ferre-nombre-validations-par-jour-{quarter}-trimestre"
HOURLY_PROFILES_DATASET = "validations-reseau-ferre-profils-horaires-par-jour-type-{quarter}-trimestre"
ARCHIVE_DATASET = "histo-validations-reseau-ferre"
WEATHER_START = "2019-01-01"


class MissingSettingError(RuntimeError):
    """A required environment variable is missing."""


def require_env(name: str) -> str:
    """Return variable `name` (after loading .env) or raise an explicit error."""
    load_dotenv()
    value = os.getenv(name, "").strip()
    if not value:
        raise MissingSettingError(f"{name} is empty: copy .env.example to .env and fill it in (see README).")
    return value


def optional_env(name: str) -> str | None:
    """Return variable `name` if set and non-empty, else None."""
    load_dotenv()
    value = os.getenv(name, "").strip()
    return value or None

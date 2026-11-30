"""Configuration: data source URLs and secrets read from the environment (.env)."""

import os

from dotenv import load_dotenv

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

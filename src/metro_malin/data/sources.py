"""Download raw sources into `data/raw/`, once: an existing file is reused unless `refresh` is set.

Each download goes to a temporary file first and is renamed when complete, so an interrupted
download never leaves a truncated file that would be reused later.
"""

import json
import logging
from datetime import date, timedelta
from pathlib import Path

import httpx

from metro_malin.config import (
    ARCHIVE_DATASET,
    DAILY_VALIDATIONS_DATASET,
    HOURLY_PROFILES_DATASET,
    IDFM_CATALOG_URL,
    IDFM_GTFS_URL,
    OPEN_METEO_ARCHIVE_URL,
    PARIS_LAT,
    PARIS_LON,
    SCHOOL_HOLIDAYS_URL,
    VALIDATION_ARCHIVE_YEARS,
    VALIDATION_QUARTERS,
    WEATHER_START,
)
from metro_malin.data.weather import DAILY_VARIABLES

logger = logging.getLogger(__name__)
DOWNLOAD_TIMEOUT = httpx.Timeout(60.0, read=600.0)


def _stream_to(client: httpx.Client, url: str, target: Path, params: dict | None = None) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    with client.stream("GET", url, params=params) as response:
        response.raise_for_status()
        with partial.open("wb") as fh:
            for chunk in response.iter_bytes(1 << 20):
                fh.write(chunk)
    partial.replace(target)
    logger.info("Downloaded", extra={"extra": {"file": str(target), "mb": round(target.stat().st_size / 1e6, 1)}})
    return target


def _needed(target: Path, refresh: bool) -> bool:
    return refresh or not target.exists()


def download_validation_archives(client: httpx.Client, raw_dir: Path, refresh: bool = False) -> list[Path]:
    """Yearly zip archives of daily validations (and hourly profiles) for the configured years."""
    response = client.get(f"{IDFM_CATALOG_URL}/{ARCHIVE_DATASET}/records", params={"limit": 100})
    response.raise_for_status()
    urls = {int(r["annee"]): r["reseau_ferre"]["url"] for r in response.json()["results"]}
    missing = set(VALIDATION_ARCHIVE_YEARS) - set(urls)
    if missing:
        raise RuntimeError(f"no archive published for {sorted(missing)}")
    paths = []
    for year in VALIDATION_ARCHIVE_YEARS:
        target = raw_dir / "validations" / f"data-rf-{year}.zip"
        if _needed(target, refresh):
            _stream_to(client, urls[year], target)
        paths.append(target)
    return paths


def download_quarterly_exports(client: httpx.Client, raw_dir: Path, template: str, refresh: bool = False) -> list[Path]:
    """The four rolling quarterly datasets, exported as ';'-separated CSV.

    These datasets are replaced when a new quarter is published, so they are re-downloaded
    when `refresh` is set.
    """
    paths = []
    for quarter in VALIDATION_QUARTERS:
        dataset = template.format(quarter=quarter)
        target = raw_dir / "validations" / f"{dataset}.csv"
        if _needed(target, refresh):
            _stream_to(client, f"{IDFM_CATALOG_URL}/{dataset}/exports/csv", target, params={"delimiter": ";"})
        paths.append(target)
    return paths


def download_gtfs(client: httpx.Client, raw_dir: Path, refresh: bool = False) -> Path:
    target = raw_dir / "gtfs" / "IDFM-gtfs.zip"
    if _needed(target, refresh):
        _stream_to(client, IDFM_GTFS_URL, target)
    return target


def download_school_holidays(client: httpx.Client, raw_dir: Path, refresh: bool = False) -> Path:
    target = raw_dir / "calendar" / "school_holidays_paris.json"
    if _needed(target, refresh):
        response = client.get(SCHOOL_HOLIDAYS_URL, params={
            "where": 'location="Paris" and start_date>="2018-08-01"',
            "order_by": "start_date",
            "limit": 100,
        })
        response.raise_for_status()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(response.json()["results"], ensure_ascii=False, indent=1), encoding="utf-8")
    return target


def download_weather(client: httpx.Client, raw_dir: Path, refresh: bool = False) -> Path:
    """Daily Paris weather from `WEATHER_START` to a week ago (the archive lags a few days)."""
    target = raw_dir / "weather" / "open_meteo_paris_daily.json"
    if _needed(target, refresh):
        response = client.get(OPEN_METEO_ARCHIVE_URL, params={
            "latitude": PARIS_LAT,
            "longitude": PARIS_LON,
            "timezone": "Europe/Paris",
            "start_date": WEATHER_START,
            "end_date": (date.today() - timedelta(days=7)).isoformat(),
            "daily": ",".join(DAILY_VARIABLES),
        })
        response.raise_for_status()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(response.text, encoding="utf-8")
    return target


def download_all(raw_dir: Path, refresh: bool = False) -> dict[str, list[Path] | Path]:
    with httpx.Client(timeout=DOWNLOAD_TIMEOUT, follow_redirects=True) as client:
        return {
            "archives": download_validation_archives(client, raw_dir, refresh),
            "daily_quarters": download_quarterly_exports(client, raw_dir, DAILY_VALIDATIONS_DATASET, refresh),
            "profile_quarters": download_quarterly_exports(client, raw_dir, HOURLY_PROFILES_DATASET, refresh),
            "gtfs": download_gtfs(client, raw_dir, refresh),
            "school_holidays": download_school_holidays(client, raw_dir, refresh),
            "weather": download_weather(client, raw_dir, refresh),
        }

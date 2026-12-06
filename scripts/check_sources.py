"""Check, read-only, that every data source of the project responds.

Removes the data risk before building the dataset: latest published validation period, yearly archives,
downloadable GTFS, Open-Meteo, and PRIM when a token is present.
Exit code 1 if a required source fails.
"""

import sys
from collections.abc import Callable
from datetime import date, timedelta

import httpx

from metro_malin.collect.prim import fetch_disruptions, parse_disruptions
from metro_malin.config import (
    HTTP_TIMEOUT_S,
    IDFM_CATALOG_URL,
    IDFM_GTFS_URL,
    OPEN_METEO_ARCHIVE_URL,
    PARIS_LAT,
    PARIS_LON,
    optional_env,
)

QUARTERS = ("1er", "2eme", "3eme", "4eme")


def check_validations(client: httpx.Client) -> str:
    """Period covered by each quarterly "validations per day" dataset (rail network)."""
    parts = []
    for quarter in QUARTERS:
        dataset = f"validations-reseau-ferre-nombre-validations-par-jour-{quarter}-trimestre"
        response = client.get(
            f"{IDFM_CATALOG_URL}/{dataset}/records",
            params={"select": "min(jour) as debut, max(jour) as fin, sum(nb_vald) as total"},
        )
        response.raise_for_status()
        row = response.json()["results"][0]
        parts.append(f"Q{quarter[0]} {str(row['debut'])[:10]}→{str(row['fin'])[:10]}")
    return " ; ".join(parts)


def check_profiles(client: httpx.Client) -> str:
    dataset = "validations-reseau-ferre-profils-horaires-par-jour-type-1er-trimestre"
    response = client.get(f"{IDFM_CATALOG_URL}/{dataset}/records", params={"group_by": "cat_jour", "limit": 20})
    response.raise_for_status()
    return "day types: " + ", ".join(sorted(r["cat_jour"] for r in response.json()["results"]))


def check_archives(client: httpx.Client) -> str:
    response = client.get(
        f"{IDFM_CATALOG_URL}/histo-validations-reseau-ferre/records", params={"limit": 50, "order_by": "annee"}
    )
    response.raise_for_status()
    years = [r["annee"] for r in response.json()["results"]]
    return f"yearly archives: {years[0]}–{years[-1]} ({len(years)} zip files)"


def check_gtfs(client: httpx.Client) -> str:
    response = client.head(IDFM_GTFS_URL)
    response.raise_for_status()
    size_mb = int(response.headers.get("content-length", 0)) / 1e6
    return f"{size_mb:.0f} MB, last modified {response.headers.get('last-modified', '?')}"


def check_open_meteo(client: httpx.Client) -> str:
    end = date.today() - timedelta(days=7)
    response = client.get(OPEN_METEO_ARCHIVE_URL, params={
        "latitude": PARIS_LAT, "longitude": PARIS_LON, "timezone": "Europe/Paris",
        "start_date": (end - timedelta(days=2)).isoformat(), "end_date": end.isoformat(),
        "daily": "temperature_2m_mean,precipitation_sum",
    })
    response.raise_for_status()
    daily = response.json()["daily"]
    return f"{len(daily['time'])} days, e.g. {daily['time'][-1]}: {daily['temperature_2m_mean'][-1]} °C"


def check_prim(client: httpx.Client) -> str:
    api_key = optional_env("PRIM_API_KEY")
    if api_key is None:
        raise LookupError("no PRIM_API_KEY in .env (see README, collector setup)")
    records = parse_disruptions(fetch_disruptions(api_key, client=client, max_attempts=1))
    metro = sum(1 for r in records if any(m.lower() == "metro" for m in r.modes))
    return f"{len(records)} current or scheduled disruptions, {metro} on the metro"


CHECKS: list[tuple[str, Callable[[httpx.Client], str], bool]] = [
    ("Validations per day (quarters)", check_validations, True),
    ("Hourly profiles", check_profiles, True),
    ("Validation archives", check_archives, True),
    ("IDFM GTFS", check_gtfs, True),
    ("Open-Meteo", check_open_meteo, True),
    ("PRIM traffic info", check_prim, False),
]


def main() -> int:
    failures = 0
    with httpx.Client(timeout=HTTP_TIMEOUT_S, follow_redirects=True) as client:
        for name, check, required in CHECKS:
            try:
                status, detail = "OK ", check(client)
            except LookupError as exc:
                status, detail = "-- ", str(exc)
            except Exception as exc:  # report the full table rather than stopping at the first failure
                status, detail = "KO ", f"{type(exc).__name__}: {exc}"[:200]
                failures += required
            print(f"[{status}] {name:<32} {detail}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

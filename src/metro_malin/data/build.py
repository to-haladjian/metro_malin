"""Build the ridership dataset: `python -m metro_malin.data.build [--refresh]`.

Outputs in `data/processed/`:

| file                     | grain                         | content                                           |
|--------------------------|-------------------------------|---------------------------------------------------|
| stations.parquet         | metro station (ZdC)           | name, coordinates, lines, first/last ridership day |
| station_daily.parquet    | station x day                 | entries (all ticket categories)                    |
| calendar.parquet         | day                           | holidays, school holidays, IDFM day type, periods  |
| weather.parquet          | day                           | Paris daily weather                                |
| hourly_profiles.parquet  | station x day type x hour     | share of the day's entries                         |
| metro_stop_times.parquet | metro stop time               | GTFS stop times with line and station, for routing |
| quality_report.json      | -                             | join and coverage checks                           |

Quality checks are hard failures (`DataQualityError`): a broken join must stop the build,
not silently shrink the dataset.
"""

import argparse
import json
import logging
import sys
from pathlib import Path

import pandas as pd

from metro_malin.config import PROCESSED_DIR, RAW_DIR
from metro_malin.data.calendar import build_calendar
from metro_malin.data.gtfs import build_metro_tables
from metro_malin.data.profiles import load_profiles
from metro_malin.data.sources import download_all
from metro_malin.data.validations import (
    combine_sources,
    iter_archive,
    label_mismatches,
    metro_gate_entries,
    normalize,
    read_text_table,
    station_code_map,
    station_daily_entries,
)
from metro_malin.data.weather import parse_daily
from metro_malin.logging_setup import setup_logging

logger = logging.getLogger(__name__)

ACTIVE_ENTRIES = 100  # a station is in service once its 7-day median reaches this many entries
MIN_STATION_MATCH = 0.95  # share of GTFS metro stations that must have ridership
MIN_ENTRY_MATCH = 0.95  # share of metro-network gate entries that must map to a GTFS metro station


class DataQualityError(RuntimeError):
    """A quality check failed; the dataset would be wrong or silently incomplete."""


def load_gate_entries(archives: list[Path], quarters: list[Path]) -> pd.DataFrame:
    frames = []
    for archive in archives:
        per_archive = [metro_gate_entries(frame) for _, frame in iter_archive(archive)]
        frames.append(pd.concat(per_archive, ignore_index=True))
    for path in quarters:
        frames.append(metro_gate_entries(normalize(read_text_table(path.read_bytes()))))
    return combine_sources(frames)


def match_stations(gates: pd.DataFrame, stations: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Map gates to GTFS metro stations; return (daily entries, gate mapping, report)."""
    metro_ids = set(stations["zdc_id"])
    mapping, unmatched = station_code_map(gates, metro_ids)
    daily = station_daily_entries(gates, mapping)
    with_data = set(daily["zdc_id"])
    suspicious = label_mismatches(mapping, stations)
    report = {
        "gtfs_metro_stations": len(metro_ids),
        "stations_with_ridership": len(with_data),
        "station_match_rate": round(len(with_data) / len(metro_ids), 4),
        "stations_without_ridership": sorted(stations.loc[~stations["zdc_id"].isin(with_data), "name"].tolist()),
        "gates_mapped": len(mapping),
        "gates_with_several_candidate_ids": int((mapping["candidate_ids"] > 1).sum()),
        "entry_match_rate": round(float(daily["entries"].sum() / gates["entries"].sum()), 4),
        "unmatched_gates_top": unmatched.head(15).to_dict("records"),
        "label_name_mismatches": suspicious.to_dict("records"),
    }
    return daily, mapping, report


def station_activity(daily: pd.DataFrame) -> pd.DataFrame:
    """First validation, start of regular service and missing days per station.

    New stations record a few test validations (single digits per day) weeks before opening;
    `active_since` is the first day whose 7-day rolling median reaches `ACTIVE_ENTRIES`.
    `missing_days` counts days without data between `active_since` and the last published
    day, ignoring the planned 2020-2021 gap; strike-day closures are counted too.
    """
    last_published = daily["date"].max()
    rows = []
    for zdc_id, series in daily.groupby("zdc_id"):
        entries = series.set_index("date")["entries"].sort_index()
        median = entries.rolling(7, min_periods=1).median()
        active = median[median >= ACTIVE_ENTRIES]
        active_since = active.index[0] if len(active) else pd.NaT
        missing, longest = 0, 0
        if pd.notna(active_since):
            expected = pd.date_range(active_since, last_published)
            expected = expected[(expected.year < 2020) | (expected.year > 2021)]
            absent = expected.difference(entries.index)
            missing = len(absent)
            if missing:
                runs = pd.Series(absent).diff().dt.days.ne(1).cumsum()
                longest = int(runs.value_counts().max())
        rows.append({"zdc_id": zdc_id, "first_day": entries.index[0], "active_since": active_since,
                     "last_day": entries.index[-1], "missing_days": missing, "longest_gap_days": longest})
    return pd.DataFrame(rows)


def coverage_report(daily: pd.DataFrame) -> dict:
    days = pd.Series(sorted(daily["date"].unique()))
    gaps = days.diff().dt.days.fillna(1)
    holes = [
        {"after": str(days[i - 1].date()), "before": str(days[i].date()), "missing_days": int(gaps[i] - 1)}
        for i in gaps[gaps > 1].index
    ]
    per_day = daily.groupby("date")["zdc_id"].nunique()
    return {
        "first_day": str(days.iloc[0].date()),
        "last_day": str(days.iloc[-1].date()),
        "days": len(days),
        "rows": len(daily),
        "date_gaps": holes,
        "stations_per_day_min": int(per_day.min()),
        "stations_per_day_median": int(per_day.median()),
    }


def check(report: dict) -> None:
    problems = []
    if report["stations"]["station_match_rate"] < MIN_STATION_MATCH:
        problems.append(f"station match rate {report['stations']['station_match_rate']} < {MIN_STATION_MATCH}")
    if report["stations"]["entry_match_rate"] < MIN_ENTRY_MATCH:
        problems.append(f"entry match rate {report['stations']['entry_match_rate']} < {MIN_ENTRY_MATCH}")
    unexpected_gaps = [g for g in report["coverage"]["date_gaps"] if not g["after"].startswith("2019-12-31")]
    if unexpected_gaps:
        problems.append(f"unexpected date gaps: {unexpected_gaps}")
    if problems:
        raise DataQualityError("; ".join(problems))


def build(raw_dir: Path = RAW_DIR, out_dir: Path = PROCESSED_DIR, refresh: bool = False) -> dict:
    files = download_all(raw_dir, refresh=refresh)
    out_dir.mkdir(parents=True, exist_ok=True)

    stations, stop_times = build_metro_tables(files["gtfs"])
    gates = load_gate_entries(files["archives"], files["daily_quarters"])
    daily, mapping, station_report = match_stations(gates, stations)

    activity = station_activity(daily)
    stations = stations.merge(activity, on="zdc_id", how="left")
    # Week-long gaps are mostly station closures (works, strikes), not publication errors:
    # reported for review, never imputed.
    gaps = stations[stations["longest_gap_days"] >= 7].sort_values("longest_gap_days", ascending=False)
    station_report["stations_with_gaps_of_7_days_or_more"] = len(gaps)
    station_report["longest_gaps_top"] = gaps.head(20)[
        ["name", "active_since", "missing_days", "longest_gap_days"]
    ].to_dict("records")

    calendar = build_calendar(
        daily["date"].min(), daily["date"].max(),
        json.loads(files["school_holidays"].read_text(encoding="utf-8")),
    )
    weather = parse_daily(json.loads(files["weather"].read_text(encoding="utf-8")))
    profiles = load_profiles(files["profile_quarters"], mapping)

    report = {
        "stations": station_report,
        "coverage": coverage_report(daily),
        "profiles": {"stations": int(profiles["zdc_id"].nunique()), "day_types": sorted(profiles["day_type"].unique())},
        "weather": {"first_day": str(weather["date"].min().date()), "last_day": str(weather["date"].max().date())},
    }
    check(report)

    stations.to_parquet(out_dir / "stations.parquet", index=False)
    daily.to_parquet(out_dir / "station_daily.parquet", index=False)
    calendar.to_parquet(out_dir / "calendar.parquet", index=False)
    weather.to_parquet(out_dir / "weather.parquet", index=False)
    profiles.to_parquet(out_dir / "hourly_profiles.parquet", index=False)
    stop_times.to_parquet(out_dir / "metro_stop_times.parquet", index=False)
    mapping.to_parquet(out_dir / "gate_station_map.parquet", index=False)
    (out_dir / "quality_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    summary = {**report["coverage"], "date_gaps": len(report["coverage"]["date_gaps"])}
    logger.info("Ridership dataset built", extra={"extra": {
        "stations": station_report["stations_with_ridership"], **summary,
    }})
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--refresh", action="store_true", help="download every source again")
    args = parser.parse_args()
    setup_logging()
    try:
        build(refresh=args.refresh)
    except DataQualityError as exc:
        logger.error(f"Data quality check failed: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

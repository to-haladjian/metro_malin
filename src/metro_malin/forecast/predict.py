"""Train on the whole history and forecast the next year: `python -m metro_malin.forecast.predict`.

Outputs in `data/processed/`:

| file                     | grain          | content                                                     |
|--------------------------|----------------|-------------------------------------------------------------|
| forecast_daily.parquet   | station x day  | p50, p90, and p50_strike (p50 x the median strike factor)   |
| usual_peak.parquet       | station        | entries in the usual weekday peak hour (crowding index = 1) |
| forecast_model/          | -              | LightGBM models and their metadata (cutoff, rounds)         |

The number of boosting rounds comes from the validation fold (`reports/forecast_evaluation.json`);
without that report, the defaults of `model.MAX_ROUNDS` would overfit, so it is required.
"""

import argparse
import json
import logging
import sys
from pathlib import Path

import pandas as pd

from metro_malin.config import PROCESSED_DIR, RAW_DIR
from metro_malin.data.calendar import build_calendar
from metro_malin.forecast.crowding import usual_peak
from metro_malin.forecast.evaluate import REPORT_PATH, TRAIN_START, _active, load
from metro_malin.forecast.features import (
    MAX_HORIZON_DAYS,
    build_frame,
    disruption_days,
    enrich_calendar,
    strike_factor,
)
from metro_malin.forecast.model import QuantileForecaster, fit
from metro_malin.logging_setup import setup_logging
from metro_malin.tracking import log_file, log_metrics, log_params, tracked_run

logger = logging.getLogger(__name__)
SCHOOL_HOLIDAYS = RAW_DIR / "calendar" / "school_holidays_paris.json"


def validated_rounds(report_path: Path = REPORT_PATH) -> dict[float, int]:
    report = json.loads(report_path.read_text(encoding="utf-8"))
    return {float(alpha): int(n) for alpha, n in report["validation"]["rounds"].items()}


def forecast_year(
    daily: pd.DataFrame,
    calendar: pd.DataFrame,
    stations: pd.DataFrame,
    rounds: dict[float, int],
) -> tuple[pd.DataFrame, QuantileForecaster]:
    """Fit on all of `daily` and forecast every station for the year after its last day.

    `calendar` must cover that year too (see `extended_calendar`).
    """
    cutoff = daily["date"].max()
    cal = enrich_calendar(calendar)
    flags = disruption_days(daily, cal)
    train_rows = _active(daily[daily["date"] >= TRAIN_START], stations)
    train = build_frame(daily, train_rows, calendar, stations, flags, cutoff, anchor="gap")
    forecaster = fit(train[train["target"].notna()], rounds=rounds)

    days = pd.date_range(cutoff + pd.Timedelta(days=1), cutoff + pd.Timedelta(days=MAX_HORIZON_DAYS))
    known = stations[stations["zdc_id"].isin(daily["zdc_id"].unique())]
    rows = pd.MultiIndex.from_product([days, known["zdc_id"]], names=["date", "zdc_id"]).to_frame(index=False)
    rows = _active(rows, stations)
    frame = build_frame(daily, rows, calendar, stations, flags, cutoff, anchor="cutoff")
    frame = frame[frame["ref_level"].notna()]
    normal = forecaster.predict(frame.assign(is_disruption=0))
    factor = strike_factor(daily, cal)
    out = frame[["date", "zdc_id", "day_type"]].assign(
        p50=normal["p50"].round(), p90=normal["p90"].round(), p50_strike=(normal["p50"] * factor).round()
    )
    out.attrs["strike_factor"] = factor
    return out.reset_index(drop=True), forecaster


def extended_calendar(daily: pd.DataFrame, school_records: list[dict]) -> pd.DataFrame:
    """Calendar from the first history day to one year after the last one."""
    start, cutoff = daily["date"].min(), daily["date"].max()
    return build_calendar(start.date(), (cutoff + pd.Timedelta(days=MAX_HORIZON_DAYS)).date(), school_records)


def run(processed_dir: Path = PROCESSED_DIR, report_path: Path = REPORT_PATH,
        school_holidays: Path = SCHOOL_HOLIDAYS) -> dict:
    daily, _, stations = load(processed_dir)
    calendar = extended_calendar(daily, json.loads(school_holidays.read_text(encoding="utf-8")))
    forecast, forecaster = forecast_year(daily, calendar, stations, validated_rounds(report_path))
    profiles = pd.read_parquet(processed_dir / "hourly_profiles.parquet")
    peaks = usual_peak(daily, calendar, profiles)

    forecast.to_parquet(processed_dir / "forecast_daily.parquet", index=False)
    peaks.to_frame().reset_index().to_parquet(processed_dir / "usual_peak.parquet", index=False)
    model_dir = processed_dir / "forecast_model"
    model_dir.mkdir(exist_ok=True)
    for alpha, model in forecaster.models.items():
        model.save_model(str(model_dir / f"p{round(alpha * 100)}.txt"))
    meta = {
        "cutoff": daily["date"].max().date().isoformat(),
        "forecast_period": [forecast["date"].min().date().isoformat(), forecast["date"].max().date().isoformat()],
        "rounds": {str(alpha): n for alpha, n in forecaster.rounds.items()},
        "stations": int(forecast["zdc_id"].nunique()),
        "strike_factor": round(forecast.attrs.get("strike_factor", 1.0), 3),
    }
    (model_dir / "metadata.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return meta


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args()
    setup_logging()
    with tracked_run("forecast-production", "train on all history, forecast next year"):
        try:
            meta = run()
        except FileNotFoundError as exc:
            logger.error(f"Missing input (run `make data` and `make eval-forecast` first): {exc}")
            return 1
        log_params({"cutoff": meta["cutoff"], "forecast_period": "..".join(meta["forecast_period"]),
                    **{f"rounds.{alpha}": n for alpha, n in meta["rounds"].items()}})
        log_metrics({"stations": meta["stations"], "strike_factor": meta["strike_factor"]})
        for path in sorted((PROCESSED_DIR / "forecast_model").iterdir()):
            log_file(path, "forecast_model")
    logger.info("Forecast written", extra={"extra": meta})
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Chronological evaluation of the entries forecast: `python -m metro_malin.forecast.evaluate`.

Each fold trains on the history up to a cutoff and forecasts a period 6 to 12 months later,
the real situation (validation data are published months late):

| fold       | history until | forecast period          | role                               |
|------------|---------------|--------------------------|------------------------------------|
| validation | 2024-12-31    | 2025-07-01 -> 2025-12-31 | number of boosting rounds          |
| test       | 2025-06-30    | 2026-01-01 -> 2026-06-30 | reported scores, touched once      |

Baselines, computed from the same truncated history:
- `last_4_weeks`: the station's mean on the same weekday over the 4 weeks before the cutoff;
- `day_type_last_year`: the station's mean per IDFM day type over the year before the cutoff;
- `same_period_last_year`: the reference level itself (the model's ratio set to 1).

Metrics: WAPE (sum of absolute errors / sum of entries) and MAE, overall and per kind of day;
P90 coverage; a 95% interval on the WAPE gap between the model and the best baseline, by
bootstrap over forecast days (days, not rows, are resampled: errors of one day are correlated
across stations).
"""

import argparse
import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from metro_malin.config import PROCESSED_DIR, PROJECT_ROOT
from metro_malin.forecast import features as feature_settings
from metro_malin.forecast import model as model_settings
from metro_malin.forecast.features import DAY_CLASS, build_frame, disruption_days, enrich_calendar
from metro_malin.forecast.model import QuantileForecaster, fit
from metro_malin.logging_setup import setup_logging
from metro_malin.tracking import flatten, log_file, log_metrics, log_params, log_text, tracked_run

logger = logging.getLogger(__name__)

TRAIN_START = pd.Timestamp("2023-01-01")  # first year whose reference year (2022) exists
NEW_STATION_SINCE = pd.Timestamp("2024-01-01")
BOOTSTRAP_SAMPLES = 1000
REPORT_PATH = PROJECT_ROOT / "reports" / "forecast_evaluation.json"
BASELINES = ("last_4_weeks", "day_type_last_year", "same_period_last_year")


@dataclass(frozen=True)
class Fold:
    name: str
    cutoff: pd.Timestamp
    start: pd.Timestamp
    end: pd.Timestamp


FOLDS = (
    Fold("validation", pd.Timestamp("2024-12-31"), pd.Timestamp("2025-07-01"), pd.Timestamp("2025-12-31")),
    Fold("test", pd.Timestamp("2025-06-30"), pd.Timestamp("2026-01-01"), pd.Timestamp("2026-06-30")),
)


def load(processed_dir: Path = PROCESSED_DIR) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    daily = pd.read_parquet(processed_dir / "station_daily.parquet")
    daily["date"] = pd.to_datetime(daily["date"])
    calendar = pd.read_parquet(processed_dir / "calendar.parquet")
    stations = pd.read_parquet(processed_dir / "stations.parquet")
    return daily, calendar, stations


def _active(rows: pd.DataFrame, stations: pd.DataFrame) -> pd.DataFrame:
    """Drop days before a station's opening to the public (pre-opening test validations)."""
    since = rows["zdc_id"].map(stations.set_index("zdc_id")["active_since"]).pipe(pd.to_datetime)
    return rows[rows["date"] >= since]


def fold_frames(daily, calendar, stations, fold: Fold) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """(training rows, forecast rows, history) of a fold, built without any post-cutoff data
    except the target entries themselves and the disruption flag of forecast days, which stands
    for an announced strike (in production it comes from the traffic messages)."""
    cal = enrich_calendar(calendar)
    history = daily[daily["date"] <= fold.cutoff]
    flags = disruption_days(history, cal)
    future_flags = disruption_days(daily, cal)
    flags = pd.concat([flags, future_flags[future_flags.index > fold.cutoff]])

    train_rows = _active(history[history["date"] >= TRAIN_START], stations)
    train = build_frame(history, train_rows, calendar, stations, flags, fold.cutoff, anchor="gap")
    train = train[train["target"].notna()]
    forecast_rows = _active(daily[daily["date"].between(fold.start, fold.end)], stations)
    forecast = build_frame(history, forecast_rows, calendar, stations, flags, fold.cutoff, anchor="cutoff")
    # A station with no history before the cutoff has no reference level: cold start, out of
    # scope of this model (reported, not silently dropped).
    cold = forecast.loc[forecast["ref_level"].isna(), "zdc_id"].unique()
    forecast.attrs["cold_start_stations"] = sorted(int(z) for z in cold)
    forecast = forecast[forecast["ref_level"].notna()]
    return train, forecast, history.assign(is_disruption=history["date"].map(flags).fillna(False).astype(bool))


def baselines(history: pd.DataFrame, forecast: pd.DataFrame, calendar: pd.DataFrame, cutoff) -> pd.DataFrame:
    """The three naive forecasts for the forecast rows (entries scale)."""
    cal = enrich_calendar(calendar)
    hist = history[~history["is_disruption"]].join(cal[["day_type"]], on="date")
    out = pd.DataFrame(index=forecast.index)

    recent = hist[hist["date"] > cutoff - pd.Timedelta(days=28)]
    by_weekday = recent.groupby(["zdc_id", recent["date"].dt.day_of_week])["entries"].mean()
    out["last_4_weeks"] = by_weekday.reindex(
        pd.MultiIndex.from_arrays([forecast["zdc_id"], forecast["date"].dt.day_of_week])
    ).to_numpy()

    year = hist[hist["date"] > cutoff - pd.Timedelta(days=365)]
    by_type = year.groupby(["zdc_id", "day_type"])["entries"].mean()
    by_class = year.groupby(["zdc_id", year["day_type"].map(DAY_CLASS)])["entries"].mean()
    out["day_type_last_year"] = by_type.reindex(
        pd.MultiIndex.from_arrays([forecast["zdc_id"], forecast["day_type"]])
    ).to_numpy()
    fallback = by_class.reindex(
        pd.MultiIndex.from_arrays([forecast["zdc_id"], forecast["day_type"].map(DAY_CLASS)])
    ).to_numpy()
    out["day_type_last_year"] = out["day_type_last_year"].fillna(pd.Series(fallback, index=out.index))
    out["last_4_weeks"] = out["last_4_weeks"].fillna(out["day_type_last_year"])

    out["same_period_last_year"] = np.expm1(forecast["ref_level"])
    return out


def wape(actual: np.ndarray, predicted: np.ndarray) -> float:
    return float(np.abs(actual - predicted).sum() / actual.sum())


def _metrics(actual: np.ndarray, predicted: np.ndarray) -> dict:
    """WAPE, MAE and bias (signed error as a share of entries: > 0 means over-forecast)."""
    return {
        "wape": wape(actual, predicted),
        "mae": float(np.abs(actual - predicted).mean()),
        "bias": float((predicted - actual).sum() / actual.sum()),
    }


def segments(forecast: pd.DataFrame, stations: pd.DataFrame) -> dict[str, pd.Series]:
    new = forecast["zdc_id"].map(pd.to_datetime(stations.set_index("zdc_id")["active_since"])) >= NEW_STATION_SINCE
    return {
        "all": pd.Series(True, index=forecast.index),
        "normal_weekdays": (forecast["day_type"] == "JOHV") & (forecast["is_disruption"] == 0),
        "school_holidays": forecast["day_type"].isin(["JOVS", "SAVS"]),
        "sundays_and_holidays": forecast["day_type"] == "DIJFP",
        "bridge_days": forecast["is_bridge"] == 1,
        "christmas_week": forecast["is_christmas_week"] == 1,
        "disruption_days": forecast["is_disruption"] == 1,
        "new_stations": new,
    }


def bootstrap_gap(forecast, actual, model_pred, baseline_pred, samples=BOOTSTRAP_SAMPLES, seed=13) -> dict:
    """WAPE(model) - WAPE(baseline) with a 95% interval, resampling forecast days."""
    frame = pd.DataFrame({"date": forecast["date"].to_numpy(), "y": actual,
                          "m": np.abs(actual - model_pred), "b": np.abs(actual - baseline_pred)})
    per_day = frame.groupby("date")[["y", "m", "b"]].sum().to_numpy()
    rng = np.random.default_rng(seed)
    draws = per_day[rng.integers(0, len(per_day), size=(samples, len(per_day)))].sum(axis=1)
    gaps = (draws[:, 1] - draws[:, 2]) / draws[:, 0]
    point = (per_day[:, 1].sum() - per_day[:, 2].sum()) / per_day[:, 0].sum()
    low, high = np.percentile(gaps, [2.5, 97.5])
    return {"wape_gap": float(point), "ci95": [float(low), float(high)]}


def score(forecast: pd.DataFrame, predictions: pd.DataFrame, stations: pd.DataFrame) -> dict:
    actual = forecast["entries"].to_numpy(dtype=float)
    candidates = ["p50", *BASELINES]
    report: dict = {"rows": len(forecast), "days": int(forecast["date"].nunique()), "segments": {}}
    for name, mask in segments(forecast, stations).items():
        mask = mask.to_numpy()
        if not mask.any():
            continue
        report["segments"][name] = {
            "rows": int(mask.sum()),
            **{c: _metrics(actual[mask], predictions[c].to_numpy()[mask]) for c in candidates},
        }
    per_station = pd.DataFrame({"zdc_id": forecast["zdc_id"], "y": actual,
                                "e": np.abs(actual - predictions["p50"].to_numpy())}).groupby("zdc_id").sum()
    station_wape = per_station["e"] / per_station["y"]
    report["station_wape"] = {"median": float(station_wape.median()), "p90": float(station_wape.quantile(0.9)),
                              "worst": {int(k): float(v) for k, v in station_wape.nlargest(5).items()}}
    report["p90_coverage"] = float((actual <= predictions["p90"].to_numpy()).mean())
    best = min(BASELINES, key=lambda c: report["segments"]["all"][c]["wape"])
    report["best_baseline"] = best
    report["model_vs_best_baseline"] = bootstrap_gap(forecast, actual, predictions["p50"].to_numpy(),
                                                     predictions[best].to_numpy())
    return report


def run_fold(daily, calendar, stations, fold: Fold, rounds=None) -> tuple[dict, QuantileForecaster, pd.DataFrame]:
    train, forecast, history = fold_frames(daily, calendar, stations, fold)
    valid = forecast if fold.name == "validation" else None
    forecaster = fit(train, valid=valid, rounds=rounds)
    predictions = pd.concat([forecaster.predict(forecast), baselines(history, forecast, calendar, fold.cutoff)], axis=1)
    report = score(forecast, predictions, stations)
    report["cold_start_stations"] = forecast.attrs.get("cold_start_stations", [])
    report.update({"cutoff": fold.cutoff.date().isoformat(), "period": [fold.start.date().isoformat(),
                   fold.end.date().isoformat()], "train_rows": len(train), "rounds": forecaster.rounds})
    return report, forecaster, forecast.assign(**predictions)


def settings() -> dict:
    """Everything that defines an evaluation run, logged as MLflow parameters."""
    params = {f"lgbm.{key}": value for key, value in model_settings.PARAMS.items()}
    params.update({
        "quantiles": model_settings.QUANTILES,
        "max_rounds": model_settings.MAX_ROUNDS,
        "early_stopping_rounds": model_settings.EARLY_STOPPING_ROUNDS,
        "features": ",".join(feature_settings.FEATURES),
        "ref_lag_days": feature_settings.REF_LAG_DAYS,
        "ref_half_window": feature_settings.REF_HALF_WINDOW,
        "growth_window": feature_settings.GROWTH_WINDOW,
        "train_anchor_gap_days": feature_settings.TRAIN_ANCHOR_GAP_DAYS,
        "disruption_ratio": feature_settings.DISRUPTION_RATIO,
        "train_start": TRAIN_START.date().isoformat(),
        "bootstrap_samples": BOOTSTRAP_SAMPLES,
    })
    for fold in FOLDS:
        params[f"{fold.name}.cutoff"] = fold.cutoff.date().isoformat()
        params[f"{fold.name}.period"] = f"{fold.start.date()}..{fold.end.date()}"
    return params


def evaluate(processed_dir: Path = PROCESSED_DIR) -> dict:
    """Both folds; within an MLflow run, the test fold's models are logged too."""
    daily, calendar, stations = load(processed_dir)
    validation, forecaster, _ = run_fold(daily, calendar, stations, FOLDS[0])
    test, test_forecaster, _ = run_fold(daily, calendar, stations, FOLDS[1], rounds=forecaster.rounds)
    for alpha, booster in test_forecaster.models.items():
        log_text(booster.model_to_string(), f"models/test_p{round(alpha * 100)}.txt")
    data = {"last_day": daily["date"].max().date().isoformat(), "rows": len(daily),
            "stations": int(daily["zdc_id"].nunique())}
    return {"data": data, "validation": validation, "test": test}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=REPORT_PATH)
    args = parser.parse_args()
    setup_logging()
    with tracked_run("forecast-evaluation", "chronological folds"):
        log_params(settings())
        report = evaluate()
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=1), encoding="utf-8")
        log_params({f"data.{key}": value for key, value in report["data"].items()})
        log_metrics(flatten({"validation": report["validation"], "test": report["test"]}))
        log_file(args.out)
    test = report["test"]["segments"]["all"]
    logger.info("Forecast evaluated", extra={"extra": {
        "test_wape": {c: round(test[c]["wape"], 4) for c in ("p50", *BASELINES)},
        "p90_coverage": round(report["test"]["p90_coverage"], 3),
        "model_vs_best_baseline": report["test"]["model_vs_best_baseline"],
    }})
    return 0


if __name__ == "__main__":
    sys.exit(main())

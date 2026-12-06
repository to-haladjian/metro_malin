"""Forecast pipeline on a synthetic network: 4 stations, 2022-2025, known growth and calendar effects."""

import json
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from metro_malin.data.calendar import build_calendar
from metro_malin.forecast import evaluate as evaluate_module
from metro_malin.forecast.crowding import crowding_index, hourly_entries, network_profile, usual_peak
from metro_malin.forecast.evaluate import (
    BASELINES,
    Fold,
    _metrics,
    baselines,
    bootstrap_gap,
    fold_frames,
    run_fold,
    score,
    wape,
)
from metro_malin.forecast.features import (
    REF_SOURCES,
    build_frame,
    disruption_days,
    enrich_calendar,
    strike_factor,
)
from metro_malin.forecast.model import fit
from metro_malin.forecast.predict import extended_calendar, forecast_year, run, validated_rounds

SCHOOL = [{"start_date": f"{y}-12-19T23:00:00+00:00", "end_date": f"{y + 1}-01-04T23:00:00+00:00",
           "description": "Vacances de Noël", "population": "-"} for y in range(2021, 2027)]
STRIKE = pd.Timestamp("2024-03-07")
GROWTH = 0.05  # per year
STATIONS = pd.DataFrame({
    "zdc_id": [1, 2, 3, 4],
    "name": ["Big", "Mid", "Small", "New"],
    "n_lines": [3, 2, 1, 1],
    "active_since": pd.to_datetime(["2022-01-01", "2022-01-01", "2022-01-01", "2025-03-01"]),
})
BASE = {1: 40000, 2: 15000, 3: 4000, 4: 6000}
DAY_TYPE_FACTOR = {"JOHV": 1.0, "JOVS": 0.8, "SAHV": 0.6, "SAVS": 0.5, "DIJFP": 0.4}


@pytest.fixture(scope="module")
def calendar() -> pd.DataFrame:
    return build_calendar("2022-01-01", "2026-12-31", SCHOOL)


@pytest.fixture(scope="module")
def daily(calendar) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    cal = calendar.set_index("date")
    rows = []
    for day in pd.date_range("2022-01-01", "2025-12-31"):
        years = (day - pd.Timestamp("2022-01-01")).days / 365.25
        factor = DAY_TYPE_FACTOR[cal.at[day, "day_type"]] * (1 + GROWTH) ** years
        if day == STRIKE:
            factor *= 0.2
        for zdc, base in BASE.items():
            if day < STATIONS.set_index("zdc_id").at[zdc, "active_since"]:
                continue
            rows.append({"date": day, "zdc_id": zdc, "entries": int(base * factor * rng.normal(1, 0.03))})
    return pd.DataFrame(rows)


@pytest.fixture(scope="module")
def profiles() -> pd.DataFrame:
    shares = np.full(24, 0.02)
    shares[8], shares[18] = 0.15, 0.13
    shares /= shares.sum()
    return pd.DataFrame(
        {"zdc_id": zdc, "day_type": dt, "hour": h, "share": shares[h]}
        for zdc in (1, 2, 3) for dt in DAY_TYPE_FACTOR for h in range(24)
    )


def frame_for(daily, calendar, cutoff, targets, anchor="cutoff"):
    history = daily[daily["date"] <= cutoff]
    flags = disruption_days(history, enrich_calendar(calendar))
    return build_frame(history, targets, calendar, STATIONS, flags, pd.Timestamp(cutoff), anchor=anchor)


def test_enrich_calendar_marks_bridges_and_christmas(calendar):
    cal = enrich_calendar(calendar)
    assert cal.at[pd.Timestamp("2025-05-30"), "is_bridge"]  # Friday after Ascension Thursday
    assert not cal.at[pd.Timestamp("2025-05-23"), "is_bridge"]
    assert cal.at[pd.Timestamp("2025-12-28"), "is_christmas_week"]
    assert cal.at[pd.Timestamp("2025-01-02"), "is_christmas_week"]
    assert not cal.at[pd.Timestamp("2025-01-03"), "is_christmas_week"]


def test_disruption_days_find_the_strike_only(daily, calendar):
    flags = disruption_days(daily, enrich_calendar(calendar))
    assert flags[flags].index.tolist() == [STRIKE]
    assert strike_factor(daily, enrich_calendar(calendar)) == pytest.approx(0.2, abs=0.03)
    assert strike_factor(daily[daily["date"] != STRIKE], enrich_calendar(calendar)) == 1.0


def test_reference_level_is_last_year_same_day_type(daily, calendar):
    target = pd.DataFrame({"date": [pd.Timestamp("2025-03-11")], "zdc_id": [1]})  # a normal Tuesday
    row = frame_for(daily, calendar, "2024-12-31", target).iloc[0]

    last_year = daily[(daily["zdc_id"] == 1) & daily["date"].between("2024-02-27", "2024-03-26")]
    last_year = last_year[last_year["date"].map(calendar.set_index("date")["day_type"]) == "JOHV"]
    last_year = last_year[last_year["date"] != STRIKE]  # disruption days are left out
    assert row["ref_source"] == REF_SOURCES["day_type"]
    assert row["ref_level"] == pytest.approx(np.log1p(last_year["entries"]).mean())
    assert row["growth"] == pytest.approx(np.log(1 + GROWTH), abs=0.02)
    assert row["ref_is_public_holiday"] == 0


def test_reference_falls_back_for_a_new_station(daily, calendar):
    target = pd.DataFrame({"date": [pd.Timestamp("2026-01-13")], "zdc_id": [4]})
    row = frame_for(daily, calendar, "2025-06-30", target).iloc[0]
    assert row["ref_source"] == REF_SOURCES["recent"]
    assert np.expm1(row["ref_level"]) == pytest.approx(6000 * 1.05 ** 3.4, rel=0.1)


def test_frame_refuses_leaks_and_long_horizons(daily, calendar):
    target = pd.DataFrame({"date": [pd.Timestamp("2025-03-11")], "zdc_id": [1]})
    flags = pd.Series(dtype=bool)
    with pytest.raises(ValueError, match="past the cutoff"):
        build_frame(daily, target, calendar, STATIONS, flags, pd.Timestamp("2024-12-31"), "cutoff")
    late = pd.DataFrame({"date": [pd.Timestamp("2026-06-01")], "zdc_id": [1]})
    with pytest.raises(ValueError, match="days after the cutoff"):
        frame_for(daily, calendar, "2024-12-31", late)
    with pytest.raises(ValueError, match="unknown anchor"):
        frame_for(daily, calendar, "2024-12-31", target, anchor="tomorrow")


@pytest.fixture(scope="module")
def small_fold() -> Fold:
    return Fold("validation", pd.Timestamp("2024-12-31"), pd.Timestamp("2025-07-01"), pd.Timestamp("2025-12-31"))


def test_fold_frames_keep_the_future_out_and_report_cold_starts(daily, calendar, small_fold):
    train, forecast, history = fold_frames(daily, calendar, STATIONS, small_fold)

    assert train["date"].max() <= small_fold.cutoff
    assert history["date"].max() <= small_fold.cutoff
    assert forecast["date"].between(small_fold.start, small_fold.end).all()
    assert forecast.attrs["cold_start_stations"] == [4]  # opened after the cutoff
    assert 4 not in set(forecast["zdc_id"])
    assert train["target"].notna().all()


def test_model_beats_last_year_when_growth_is_steady(daily, calendar, small_fold):
    report, forecaster, predictions = run_fold(daily, calendar, STATIONS, small_fold)

    all_days = report["segments"]["all"]
    assert all_days["p50"]["wape"] < all_days["same_period_last_year"]["wape"]
    assert (predictions["p90"] >= predictions["p50"]).all()
    assert 0.6 < report["p90_coverage"] <= 1.0
    assert set(forecaster.rounds) == {0.5, 0.9}
    assert report["cold_start_stations"] == [4]
    assert report["best_baseline"] in BASELINES


def test_baselines_and_metrics(daily, calendar, small_fold):
    _, forecast, history = fold_frames(daily, calendar, STATIONS, small_fold)
    naive = baselines(history, forecast, calendar, small_fold.cutoff)

    assert list(naive.columns) == list(BASELINES)
    assert naive.notna().all().all()
    actual = np.array([100.0, 200.0])
    assert wape(actual, np.array([110.0, 190.0])) == pytest.approx(20 / 300)
    assert _metrics(actual, np.array([120.0, 210.0]))["bias"] == pytest.approx(30 / 300)


def test_bootstrap_interval_contains_the_point_estimate():
    dates = pd.Series(pd.date_range("2025-01-01", periods=50).repeat(3))
    rng = np.random.default_rng(1)
    actual = rng.uniform(900, 1100, len(dates))
    gap = bootstrap_gap(pd.DataFrame({"date": dates}), actual, actual * 1.02, actual * 1.10, samples=200)
    low, high = gap["ci95"]
    assert low <= gap["wape_gap"] <= high < 0


def test_score_reports_segments_and_station_spread(daily, calendar, small_fold):
    _, forecast, history = fold_frames(daily, calendar, STATIONS, small_fold)
    predictions = baselines(history, forecast, calendar, small_fold.cutoff)
    predictions["p50"] = predictions["same_period_last_year"]
    predictions["p90"] = predictions["p50"] * 1.2

    report = score(forecast, predictions, STATIONS)

    assert {"all", "normal_weekdays", "christmas_week"} <= set(report["segments"])
    assert report["station_wape"]["median"] > 0
    assert report["model_vs_best_baseline"]["wape_gap"] >= 0


def test_forecast_year_covers_the_next_year(daily, calendar):
    history = daily[daily["date"] <= "2025-06-30"]
    forecast, forecaster = forecast_year(history, calendar, STATIONS, rounds={0.5: 50, 0.9: 50})

    assert forecast["date"].min() == pd.Timestamp("2025-07-01")
    assert forecast["date"].max() == pd.Timestamp("2026-06-30")
    assert set(forecast["zdc_id"]) == {1, 2, 3, 4}
    assert forecast[["p50", "p90", "p50_strike"]].notna().all().all()
    assert (forecast["p90"] >= forecast["p50"]).all()
    # One synthetic strike at 20% of the usual traffic: the strike scenario keeps about 20%.
    assert forecast["p50_strike"].sum() / forecast["p50"].sum() == pytest.approx(0.2, abs=0.03)


def test_crowding_index_is_one_at_a_normal_weekday_peak(daily, calendar, profiles):
    peaks = usual_peak(daily, calendar, profiles)
    shares = profiles.query("zdc_id == 1 and day_type == 'JOHV'")["share"]
    assert peaks[1] == pytest.approx(daily.query("zdc_id == 1 and date >= '2025-01-01'")["entries"].median()
                                     * shares.max(), rel=0.1)

    day = pd.Timestamp("2026-03-10")  # a normal Tuesday
    forecast = pd.DataFrame({"date": day, "zdc_id": [1, 2, 4], "day_type": "JOHV",
                             "p50": [peaks[1] / shares.max(), 1000.0, 500.0], "p90": 0.0, "p50_strike": 0.0})
    index = crowding_index(forecast, profiles, peaks, datetime(2026, 3, 10, 8, 15))
    assert index[1] == pytest.approx(1.0)
    assert 4 not in index or index[4] > 0  # no profile: network average share is used

    station_4 = hourly_entries(forecast, profiles, day, 8)[4]
    average_share = network_profile(profiles).query("day_type == 'JOHV' and hour == 8")["share"].iloc[0]
    assert station_4 == pytest.approx(500 * average_share)
    with pytest.raises(ValueError, match="unknown scenario"):
        hourly_entries(forecast, profiles, day, 8, scenario="p99")
    with pytest.raises(LookupError, match="no forecast"):
        hourly_entries(forecast, profiles, pd.Timestamp("2027-01-01"), 8)


def test_run_writes_forecast_peaks_and_models(tmp_path, daily, calendar, profiles, monkeypatch):
    daily[daily["date"] <= "2025-06-30"].to_parquet(tmp_path / "station_daily.parquet", index=False)
    calendar.to_parquet(tmp_path / "calendar.parquet", index=False)
    STATIONS.to_parquet(tmp_path / "stations.parquet", index=False)
    profiles.to_parquet(tmp_path / "hourly_profiles.parquet", index=False)
    report = tmp_path / "evaluation.json"
    report.write_text(json.dumps({"validation": {"rounds": {"0.5": 40, "0.9": 40}}}))
    school = tmp_path / "school.json"
    school.write_text(json.dumps(SCHOOL))

    assert validated_rounds(report) == {0.5: 40, 0.9: 40}
    meta = run(tmp_path, report, school)

    assert meta["forecast_period"] == ["2025-07-01", "2026-06-30"]
    assert (tmp_path / "forecast_model" / "p50.txt").exists()
    assert not pd.read_parquet(tmp_path / "usual_peak.parquet").empty
    assert extended_calendar(daily, SCHOOL)["date"].max() == pd.Timestamp("2026-12-31")

    monkeypatch.setattr("sys.argv", ["evaluate", "--out", str(tmp_path / "out.json")])
    fold = {"segments": {"all": {c: {"wape": 0.1} for c in ("p50", *BASELINES)}},
            "p90_coverage": 0.9, "model_vs_best_baseline": {"wape_gap": 0.0, "ci95": [0.0, 0.0]}}
    monkeypatch.setattr(evaluate_module, "evaluate", lambda: {"data": {"rows": 1}, "validation": fold, "test": fold})
    assert evaluate_module.main() == 0
    assert json.loads((tmp_path / "out.json").read_text())["test"]["p90_coverage"] == 0.9


def test_fit_with_early_stopping_records_rounds(daily, calendar, small_fold):
    train, forecast, _ = fold_frames(daily, calendar, STATIONS, small_fold)
    forecaster = fit(train, valid=forecast, quantiles=(0.5,))
    assert 0 < forecaster.rounds[0.5] <= 2000

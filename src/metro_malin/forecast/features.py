"""Features for the daily entries forecast of each metro station.

Constraint that shapes everything: validation data are published months late (data end on
30 June 2026 while routing runs in December 2026), so a forecast is always 5 to 12 months
ahead. Last week's entries are never known; last year's are.

The model therefore predicts the log ratio of entries to a **reference level**: the station's
mean log entries on the same IDFM day type, within +-14 days of the same date one year earlier
(364 days, so weekdays align). When that is missing (a new station, a day type absent last
year), the reference falls back to the same weekday class (weekday / Saturday / Sunday), then
to the station's last 91 days of that class before the cutoff. `ref_source` records which.

Every feature is computed from the history up to the fold's cutoff only: the history is
truncated before anything is derived from it, so no future value can leak in.
"""

import numpy as np
import pandas as pd

REF_LAG_DAYS = 364
REF_HALF_WINDOW = 14
GROWTH_WINDOW = 91
# Training rows imitate the forecast gap: their "cutoff" for the growth feature lies this
# many days before the target date (the middle of the real 5 to 12 month horizon).
TRAIN_ANCHOR_GAP_DAYS = 270
MAX_HORIZON_DAYS = 365
# A day whose network total falls below this share of the usual level for its day type,
# outside public holidays and the Christmas week, is a network-wide disruption (strike).
DISRUPTION_RATIO = 0.6

DAY_TYPES = ("JOHV", "JOVS", "SAHV", "SAVS", "DIJFP")
DAY_CLASS = {"JOHV": "weekday", "JOVS": "weekday", "SAHV": "saturday", "SAVS": "saturday", "DIJFP": "sunday"}
REF_SOURCES = {"day_type": 0, "day_class": 1, "recent": 2}

FEATURES = [
    "zdc_id", "day_type_code", "day_of_week", "month", "doy_sin", "doy_cos",
    "is_public_holiday", "is_school_holiday", "is_bridge", "is_christmas_week", "is_olympics", "is_disruption",
    "ref_is_public_holiday", "ref_is_school_holiday", "ref_is_olympics", "ref_source",
    "ref_level", "growth", "n_lines", "age_days",
]
CATEGORICAL = ["zdc_id", "day_type_code"]


def christmas_week(dates: pd.Series) -> pd.Series:
    """24 December to 2 January."""
    return ((dates.dt.month == 12) & (dates.dt.day >= 24)) | ((dates.dt.month == 1) & (dates.dt.day <= 2))


def enrich_calendar(calendar: pd.DataFrame) -> pd.DataFrame:
    """Calendar plus bridge days and the Christmas week, indexed by date."""
    cal = calendar.copy()
    cal["date"] = pd.to_datetime(cal["date"])
    cal = cal.set_index("date").sort_index()
    holiday = cal["is_public_holiday"].astype(bool)
    dow = cal.index.day_of_week
    # A Monday before a Tuesday holiday, or a Friday after a Thursday holiday.
    before_holiday, after_holiday = holiday.shift(-1, fill_value=False), holiday.shift(1, fill_value=False)
    cal["is_bridge"] = ((dow == 0) & before_holiday) | ((dow == 4) & after_holiday)
    cal["is_christmas_week"] = christmas_week(cal.index.to_series())
    cal["is_olympics"] = cal["is_olympics_2024"].astype(bool) | cal["is_paralympics_2024"].astype(bool)
    return cal


def network_ratio(daily: pd.DataFrame, calendar: pd.DataFrame) -> pd.Series:
    """Network total of each date over its usual level (rolling median of the same day type
    over +-28 days)."""
    total = daily.groupby("date")["entries"].sum()
    days = pd.date_range(total.index.min(), total.index.max())
    total = total.reindex(days)
    day_type = calendar["day_type"].reindex(days)
    usual = pd.Series(np.nan, index=days)
    for name in DAY_TYPES:
        same = total.where(day_type == name)
        usual = usual.fillna(same.rolling(57, center=True, min_periods=5).median().where(day_type == name))
    return (total / usual).rename("ratio")


def disruption_days(daily: pd.DataFrame, calendar: pd.DataFrame) -> pd.Series:
    """Network-wide disruption flag per date (strikes): a low ratio outside holidays and Christmas."""
    ratio = network_ratio(daily, calendar)
    days = ratio.index
    excluded = calendar["is_public_holiday"].reindex(days).fillna(False).astype(bool) | christmas_week(days.to_series())
    return ((ratio < DISRUPTION_RATIO) & ~excluded).rename("is_disruption")


def strike_factor(daily: pd.DataFrame, calendar: pd.DataFrame) -> float:
    """Median share of the usual traffic left on past disruption days.

    Strike days are too few (about ten a year at most) for the model to learn their effect, so
    the "strike announced" scenario applies this factor instead. Severity varies a lot between
    strikes (from about 10% to 55% of the usual traffic): the factor is a central scenario.
    """
    ratio = network_ratio(daily, calendar)
    flags = disruption_days(daily, calendar)
    return float(ratio[flags].median()) if flags.any() else 1.0


def _rolling_mean(matrix: pd.DataFrame, window: int, center: bool, min_count: int) -> pd.DataFrame:
    """NaN-aware rolling mean over dates (rows)."""
    sums = matrix.fillna(0.0).rolling(window, center=center, min_periods=1).sum()
    counts = matrix.notna().astype(float).rolling(window, center=center, min_periods=1).sum()
    return (sums / counts).where(counts >= min_count)


def _long(matrix: pd.DataFrame, name: str) -> pd.Series:
    out = matrix.stack(future_stack=True).rename(name)
    out.index.names = ["date", "zdc_id"]
    return out


def _lookup(table: pd.Series, dates: pd.Series, stations: pd.Series) -> np.ndarray:
    index = pd.MultiIndex.from_arrays([dates, stations])
    return table.reindex(index).to_numpy()


def log_matrix(history: pd.DataFrame, disruptions: pd.Series) -> pd.DataFrame:
    """Date x station matrix of log1p(entries), one row per calendar day, disruption days blanked."""
    matrix = history.pivot(index="date", columns="zdc_id", values="entries")
    matrix = np.log1p(matrix.reindex(pd.date_range(matrix.index.min(), matrix.index.max())))
    blanked = disruptions.reindex(matrix.index).fillna(False).astype(bool)
    return matrix.mask(blanked, np.nan)


def build_frame(
    history: pd.DataFrame,
    targets: pd.DataFrame,
    calendar: pd.DataFrame,
    stations: pd.DataFrame,
    disruptions: pd.Series,
    cutoff: pd.Timestamp,
    anchor: str,
) -> pd.DataFrame:
    """Feature rows for `targets` (columns date, zdc_id; entries if known).

    `history` must end at `cutoff` (checked). `anchor` sets where the growth feature is read:
    "cutoff" for forecast rows, "gap" for training rows (target date - TRAIN_ANCHOR_GAP_DAYS).
    """
    if history["date"].max() > cutoff:
        raise ValueError("the history goes past the cutoff: features would leak the future")
    if targets["date"].max() > cutoff + pd.Timedelta(days=MAX_HORIZON_DAYS):
        raise ValueError(f"targets more than {MAX_HORIZON_DAYS} days after the cutoff: no reference year")

    cal = enrich_calendar(calendar)
    matrix = log_matrix(history, disruptions)
    day_type_of = cal["day_type"].reindex(matrix.index)
    frame = targets.copy()
    frame["date"] = pd.to_datetime(frame["date"])
    frame = frame.join(cal, on="date")
    frame["is_disruption"] = disruptions.reindex(frame["date"]).fillna(False).to_numpy()

    # Reference level: same day type around the same date last year, then same day class.
    ref_date = frame["date"] - pd.Timedelta(days=REF_LAG_DAYS)
    by_type = {
        name: _long(_rolling_mean(matrix.where(day_type_of == name, axis=0), 2 * REF_HALF_WINDOW + 1, True, 2), name)
        for name in DAY_TYPES
    }
    classes = sorted(set(DAY_CLASS.values()))
    class_of = day_type_of.map(DAY_CLASS)
    by_class = {
        name: _long(_rolling_mean(matrix.where(class_of == name, axis=0), 2 * REF_HALF_WINDOW + 1, True, 2), name)
        for name in classes
    }
    ref_type = np.full(len(frame), np.nan)
    ref_class = np.full(len(frame), np.nan)
    for name in DAY_TYPES:
        rows = (frame["day_type"] == name).to_numpy()
        ref_type[rows] = _lookup(by_type[name], ref_date[rows], frame.loc[rows, "zdc_id"])
    frame_class = frame["day_type"].map(DAY_CLASS)
    for name in classes:
        rows = (frame_class == name).to_numpy()
        ref_class[rows] = _lookup(by_class[name], ref_date[rows], frame.loc[rows, "zdc_id"])
    recent = {
        name: matrix.where(class_of == name, axis=0).iloc[-GROWTH_WINDOW:].mean() for name in classes
    }
    ref_recent = np.array([recent[c].get(z, np.nan) for c, z in zip(frame_class, frame["zdc_id"])])
    frame["ref_level"] = np.where(~np.isnan(ref_type), ref_type, np.where(~np.isnan(ref_class), ref_class, ref_recent))
    frame["ref_source"] = np.where(
        ~np.isnan(ref_type), REF_SOURCES["day_type"],
        np.where(~np.isnan(ref_class), REF_SOURCES["day_class"], REF_SOURCES["recent"]),
    )
    ref_cal = cal.reindex(ref_date)
    frame["ref_is_public_holiday"] = ref_cal["is_public_holiday"].fillna(False).astype(bool).to_numpy()
    frame["ref_is_school_holiday"] = ref_cal["is_school_holiday"].fillna(False).astype(bool).to_numpy()
    frame["ref_is_olympics"] = ref_cal["is_olympics"].fillna(False).astype(bool).to_numpy()

    # Growth: the station's weekday level over the last 91 days vs the same 91 days a year earlier.
    weekday_level = _rolling_mean(matrix.where(class_of == "weekday", axis=0), GROWTH_WINDOW, False, 20)
    growth = _long(weekday_level - weekday_level.shift(REF_LAG_DAYS), "growth")
    if anchor == "cutoff":
        anchor_dates = pd.Series(cutoff, index=frame.index)
    elif anchor == "gap":
        anchor_dates = frame["date"] - pd.Timedelta(days=TRAIN_ANCHOR_GAP_DAYS)
    else:
        raise ValueError(f"unknown anchor: {anchor}")
    frame["growth"] = _lookup(growth, anchor_dates, frame["zdc_id"])

    static = stations.set_index("zdc_id")[["n_lines", "active_since"]]
    frame = frame.join(static, on="zdc_id")
    frame["age_days"] = (frame["date"] - pd.to_datetime(frame["active_since"])).dt.days
    frame["day_type_code"] = frame["day_type"].map({name: i for i, name in enumerate(DAY_TYPES)})
    frame["day_of_week"] = frame["date"].dt.day_of_week
    frame["month"] = frame["date"].dt.month
    doy = 2 * np.pi * frame["date"].dt.day_of_year / 365.25
    frame["doy_sin"], frame["doy_cos"] = np.sin(doy), np.cos(doy)
    for column in ("is_public_holiday", "is_school_holiday", "is_bridge", "is_christmas_week", "is_olympics",
                   "is_disruption", "ref_is_public_holiday", "ref_is_school_holiday", "ref_is_olympics"):
        frame[column] = frame[column].astype(bool).astype(int)
    if "entries" in frame:
        frame["target"] = np.log1p(frame["entries"]) - frame["ref_level"]
    return frame

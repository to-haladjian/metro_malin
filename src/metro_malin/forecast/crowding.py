"""Crowding index per station and hour, the input of crowding-aware routing.

    index = forecast entries in that hour / entries in the station's usual weekday peak hour

1 means "as busy as a normal weekday rush at this station"; 0.3 is a quiet off-peak hour.
The index compares a station with itself, so a network-wide error on the yearly level (the
main source of forecast error, see `docs/forecast.md`) moves every station alike and barely
changes which route is the quieter one.

Entries count people entering the station, not the load on board: the index is a proxy of
platform crowding, stated as such to the traveller.
"""

from collections.abc import Mapping
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd

PARIS = ZoneInfo("Europe/Paris")
PEAK_WINDOW_DAYS = 365
SCENARIOS = ("p50", "p90", "p50_strike")


def network_profile(profiles: pd.DataFrame) -> pd.DataFrame:
    """Average hourly shares per day type, for stations without their own profile."""
    return profiles.groupby(["day_type", "hour"], as_index=False)["share"].mean()


def usual_peak(daily: pd.DataFrame, calendar: pd.DataFrame, profiles: pd.DataFrame) -> pd.Series:
    """Entries in each station's usual weekday peak hour: median entries on normal weekdays
    (JOHV) over the last year, times the largest hourly share of its JOHV profile."""
    cal = calendar.assign(date=pd.to_datetime(calendar["date"])).set_index("date")["day_type"]
    last = daily["date"].max()
    recent = daily[daily["date"] > last - pd.Timedelta(days=PEAK_WINDOW_DAYS)]
    weekdays = recent[recent["date"].map(cal) == "JOHV"]
    level = weekdays.groupby("zdc_id")["entries"].median()
    peak_share = profiles[profiles["day_type"] == "JOHV"].groupby("zdc_id")["share"].max()
    default_share = network_profile(profiles).query("day_type == 'JOHV'")["share"].max()
    return (level * peak_share.reindex(level.index).fillna(default_share)).rename("peak_entries")


def hourly_entries(
    forecast: pd.DataFrame, profiles: pd.DataFrame, day: pd.Timestamp, hour: int, scenario: str = "p50"
) -> pd.Series:
    """Forecast entries per station during `hour` (0-23) of `day`."""
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario}, expected one of {SCENARIOS}")
    rows = forecast[forecast["date"] == day]
    if rows.empty:
        raise LookupError(f"no forecast for {day.date()}")
    day_type = rows["day_type"].iloc[0]
    shares = profiles[(profiles["day_type"] == day_type) & (profiles["hour"] == hour)].set_index("zdc_id")["share"]
    default = network_profile(profiles).query("day_type == @day_type and hour == @hour")["share"]
    share = rows["zdc_id"].map(shares).fillna(float(default.iloc[0]) if len(default) else 0.0)
    return pd.Series((rows[scenario] * share).to_numpy(), index=rows["zdc_id"].to_numpy(), name="entries")


def crowding_index(
    forecast: pd.DataFrame,
    profiles: pd.DataFrame,
    peaks: pd.Series,
    when: datetime,
    scenario: str = "p50",
) -> Mapping[int, float]:
    """{zdc_id: index} for the clock hour of `when` (read in Paris time)."""
    local = when.astimezone(PARIS) if when.tzinfo else when
    entries = hourly_entries(forecast, profiles, pd.Timestamp(local.date()), local.hour, scenario)
    index = (entries / peaks.reindex(entries.index)).dropna()
    return {int(zdc): float(value) for zdc, value in index.items()}

"""Daily weather in Paris from the Open-Meteo archive (ERA5 reanalysis, free, no key)."""

import pandas as pd

DAILY_VARIABLES = (
    "temperature_2m_mean",
    "temperature_2m_max",
    "precipitation_sum",
    "snowfall_sum",
    "wind_speed_10m_max",
)


def parse_daily(payload: dict) -> pd.DataFrame:
    """Open-Meteo `daily` block -> one row per date; trailing days not yet computed are dropped."""
    daily = payload["daily"]
    frame = pd.DataFrame({"date": pd.to_datetime(daily["time"]), **{v: daily[v] for v in DAILY_VARIABLES}})
    frame = frame.dropna(subset=list(DAILY_VARIABLES), how="all")
    return frame.rename(columns={
        "temperature_2m_mean": "temp_mean_c",
        "temperature_2m_max": "temp_max_c",
        "precipitation_sum": "precipitation_mm",
        "snowfall_sum": "snowfall_cm",
        "wind_speed_10m_max": "wind_max_kmh",
    })

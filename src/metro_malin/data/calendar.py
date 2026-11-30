"""Daily calendar: public holidays, Paris school holidays, IDFM day type, special periods.

School holiday records come from the Ministry of Education open data. Their timestamps are
UTC midnights of Paris dates: `start_date` is the first day off, `end_date` is the day
school resumes (excluded). The "Enseignants" rows duplicate the pupils' summer holidays and
are ignored.

IDFM day types (used by the hourly profiles):
JOHV working day outside school holidays, JOVS working day in school holidays,
SAHV Saturday outside school holidays, SAVS Saturday in school holidays,
DIJFP Sunday or public holiday.
"""

from datetime import date

import holidays
import pandas as pd

PARIS = "Europe/Paris"
SPECIAL_PERIODS = {
    "olympics_2024": ("2024-07-26", "2024-08-11"),
    "paralympics_2024": ("2024-08-28", "2024-09-08"),
}


def school_holiday_periods(records: list[dict]) -> pd.DataFrame:
    """Turn API records into (name, start, end) Paris-date periods, end excluded."""
    rows = [
        {
            "name": r["description"],
            "start": pd.Timestamp(r["start_date"]).tz_convert(PARIS).normalize().tz_localize(None),
            "end": pd.Timestamp(r["end_date"]).tz_convert(PARIS).normalize().tz_localize(None),
        }
        for r in records
        if r.get("population") != "Enseignants"
    ]
    periods = pd.DataFrame(rows, columns=["name", "start", "end"])
    return periods.drop_duplicates().sort_values("start", ignore_index=True)


def build_calendar(start: str | date, end: str | date, school_records: list[dict]) -> pd.DataFrame:
    """One row per day between `start` and `end` (inclusive) with calendar features."""
    days = pd.DataFrame({"date": pd.date_range(start, end, freq="D")})
    years = range(days["date"].dt.year.min(), days["date"].dt.year.max() + 1)
    public = holidays.France(years=years)

    days["day_of_week"] = days["date"].dt.day_of_week
    days["is_weekend"] = days["day_of_week"] >= 5
    days["public_holiday"] = days["date"].dt.date.map(public.get)
    days["is_public_holiday"] = days["public_holiday"].notna()

    days["school_holiday"] = None
    for period in school_holiday_periods(school_records).itertuples():
        mask = (days["date"] >= period.start) & (days["date"] < period.end)
        days.loc[mask, "school_holiday"] = period.name
    days["is_school_holiday"] = days["school_holiday"].notna()

    days["day_type"] = day_types(days)
    for name, (first, last) in SPECIAL_PERIODS.items():
        days[f"is_{name}"] = days["date"].between(first, last)
    return days


def day_types(days: pd.DataFrame) -> pd.Series:
    """IDFM day type for each row (needs day_of_week, is_public_holiday, is_school_holiday)."""
    sunday_or_holiday = (days["day_of_week"] == 6) | days["is_public_holiday"]
    saturday = days["day_of_week"] == 5
    school = days["is_school_holiday"]
    return pd.Series(
        [
            "DIJFP" if s else ("SAVS" if sat and sch else "SAHV" if sat else "JOVS" if sch else "JOHV")
            for s, sat, sch in zip(sunday_or_holiday, saturday, school)
        ],
        index=days.index,
    )

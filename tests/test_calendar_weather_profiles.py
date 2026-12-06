import pandas as pd
import pytest

from metro_malin.data.calendar import build_calendar, school_holiday_periods
from metro_malin.data.profiles import average_profiles, normalize_profiles
from metro_malin.data.weather import parse_daily

# Real record shapes from the Ministry of Education API (UTC midnights of Paris dates).
SCHOOL_RECORDS = [
    {"description": "Vacances de la Toussaint", "population": "-",
     "start_date": "2024-10-18T22:00:00+00:00", "end_date": "2024-11-03T23:00:00+00:00"},
    {"description": "Vacances d'Été", "population": "Élèves",
     "start_date": "2024-07-04T22:00:00+00:00", "end_date": "2024-08-31T22:00:00+00:00"},
    {"description": "Vacances d'Été", "population": "Enseignants",
     "start_date": "2024-07-04T22:00:00+00:00", "end_date": "2024-08-28T22:00:00+00:00"},
]


def test_school_periods_are_paris_dates_end_excluded():
    periods = school_holiday_periods(SCHOOL_RECORDS)
    toussaint = periods[periods["name"] == "Vacances de la Toussaint"].iloc[0]
    assert toussaint["start"] == pd.Timestamp("2024-10-19")  # first day off (Saturday)
    assert toussaint["end"] == pd.Timestamp("2024-11-04")  # school resumes (Monday)
    assert len(periods) == 2  # the teachers' duplicate is ignored


@pytest.mark.parametrize("day, day_type", [
    ("2024-10-18", "JOHV"),  # Friday before the holidays
    ("2024-10-19", "SAVS"),  # Saturday, first day of holidays
    ("2024-10-21", "JOVS"),  # Monday in holidays
    ("2024-11-01", "DIJFP"),  # All Saints' Day, a public holiday
    ("2024-11-04", "JOHV"),  # school resumes
    ("2024-11-09", "SAHV"),
    ("2024-11-10", "DIJFP"),  # Sunday
])
def test_day_types(day, day_type):
    calendar = build_calendar("2024-07-01", "2024-11-30", SCHOOL_RECORDS).set_index("date")
    assert calendar.loc[day, "day_type"] == day_type


def test_calendar_flags_holidays_and_special_periods():
    calendar = build_calendar("2024-07-01", "2024-09-30", SCHOOL_RECORDS).set_index("date")
    assert calendar.loc["2024-07-14", "public_holiday"] is not None
    assert calendar.loc["2024-08-01", "is_olympics_2024"]
    assert not calendar.loc["2024-08-20", "is_olympics_2024"]
    assert calendar.loc["2024-09-01", "is_paralympics_2024"]
    assert calendar.loc["2024-08-30", "is_school_holiday"] and not calendar.loc["2024-09-02", "is_school_holiday"]


def test_parse_daily_weather_drops_days_not_yet_computed():
    payload = {"daily": {
        "time": ["2026-11-20", "2026-11-21"],
        "temperature_2m_mean": [5.1, None], "temperature_2m_max": [8.0, None],
        "precipitation_sum": [0.2, None], "snowfall_sum": [0.0, None], "wind_speed_10m_max": [12.0, None],
    }}
    weather = parse_daily(payload)
    assert weather["date"].tolist() == [pd.Timestamp("2026-11-20")]
    assert weather.iloc[0]["precipitation_mm"] == 0.2


def test_profiles_are_mapped_averaged_and_renormalised():
    raw = pd.DataFrame({
        "code_stif_trns": ["100.0"] * 4 + ["800"],
        "code_stif_res": ["110"] * 4 + ["803"],
        "code_stif_arret": ["497", "497", "44057", "44057", "3"],
        "cat_jour": ["JOHV"] * 5,
        "trnc_horr_60": ["7H-8H", "8H-9H", "7H-8H", "8H-9H", "7H-8H"],
        "pourcentage_validations": ["40", "50", "60", "30", "100"],  # sums of 90 and 90, not 100
    })
    gates = normalize_profiles(raw)
    assert set(gates["station_code"]) == {"497", "44057"}  # the SNCF gate is dropped
    mapping = pd.DataFrame({"trns": ["100", "100"], "res": ["110", "110"],
                            "station_code": ["497", "44057"], "zdc_id": [70645, 70645]})
    profile = average_profiles([gates], mapping).set_index("hour")["share"]
    assert profile.sum() == pytest.approx(1.0)
    assert profile.loc[7] == pytest.approx(0.5 / 0.9)

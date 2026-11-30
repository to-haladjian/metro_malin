"""Full build on tiny local fixtures: every source format, the stop-code mapping and the outputs."""

import json
import zipfile

import pandas as pd
import pytest

from metro_malin.data import build as build_module
from tests.test_calendar_weather_profiles import SCHOOL_RECORDS
from tests.test_gtfs import write_gtfs

ARCHIVE_HEADER = "JOUR\tCODE_STIF_TRNS\tCODE_STIF_RES\tCODE_STIF_ARRET\tLIBELLE_ARRET\tID_ZDC\tCATEGORIE_TITRE\tNB_VALD"
CSV_HEADER = "jour;code_stif_trns;code_stif_res;code_stif_arret;ida;libelle_arret;categorie_titre;nb_vald"
PROFILE_HEADER = (
    "code_stif_trns;code_stif_res;code_stif_arret;id_zdc;libelle_arret;cat_jour;trnc_horr_60;pourcentage_validations"
)


@pytest.fixture
def raw_files(tmp_path):
    raw = tmp_path / "raw"
    (raw / "validations").mkdir(parents=True)

    # Yearly archive (UTF-16, tab): Châtelet's gate carries a stale id (999) in 2024.
    archive = raw / "validations" / "data-rf-2024.zip"
    rows = []
    for day in pd.date_range("2024-10-28", "2024-11-03"):
        d = day.strftime("%d/%m/%Y")
        rows += [f"{d}\t100\t110\t1\tCHATELET\t999\tNavigo\t1000",
                 f"{d}\t100\t110\t2\tHOTEL DE VILLE\t200\tNavigo\t400",
                 f"{d}\t100\t110\t3\tBOTZARIS\t300\tNavigo\t50"]
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("data-rf-2024/2024_T4_NB_FER.txt", ("\n".join([ARCHIVE_HEADER, *rows]) + "\n").encode("utf-16"))

    # Quarterly export (';' CSV with BOM): overlaps the archive on 2024-11-03, then the correct id.
    quarter = raw / "validations" / "daily-q1.csv"
    rows = [f"{day:%Y-%m-%d};100;110;1;100.0;CHATELET;Navigo;2000"
            for day in pd.date_range("2024-11-03", "2024-11-05")]
    rows += [f"{day:%Y-%m-%d};100;110;{code};{zdc};{label};Navigo;10"
             for day in pd.date_range("2024-11-04", "2024-11-05")
             for code, zdc, label in [("2", "200", "HOTEL DE VILLE"), ("3", "300", "BOTZARIS")]]
    quarter.write_text("﻿" + "\n".join([CSV_HEADER, *rows]) + "\n", encoding="utf-8")

    profile = raw / "validations" / "profiles-q1.csv"
    profile.write_text("\n".join([PROFILE_HEADER,
                                  "100.0;110;1;100;CHATELET;JOHV;8H-9H;60",
                                  "100.0;110;1;100;CHATELET;JOHV;18H-19H;40"]) + "\n", encoding="utf-8")

    school = raw / "school.json"
    school.write_text(json.dumps(SCHOOL_RECORDS), encoding="utf-8")
    weather = raw / "weather.json"
    days = [f"{d:%Y-%m-%d}" for d in pd.date_range("2024-10-28", "2024-11-05")]
    weather.write_text(json.dumps({"daily": {"time": days, **{v: [1.0] * len(days) for v in (
        "temperature_2m_mean", "temperature_2m_max", "precipitation_sum", "snowfall_sum", "wind_speed_10m_max")}}}))

    return {
        "archives": [archive], "daily_quarters": [quarter], "profile_quarters": [profile],
        "gtfs": write_gtfs(tmp_path / "gtfs.zip"), "school_holidays": school, "weather": weather,
    }


def test_build_writes_consistent_outputs(tmp_path, raw_files, monkeypatch):
    monkeypatch.setattr(build_module, "download_all", lambda raw_dir, refresh=False: raw_files)
    out = tmp_path / "processed"

    report = build_module.build(raw_dir=tmp_path / "raw", out_dir=out)

    daily = pd.read_parquet(out / "station_daily.parquet")
    chatelet = daily[daily["zdc_id"] == 100].set_index("date")["entries"]
    # Stale id 999 is remapped through the stop code; the overlapping day counts once (archive).
    assert chatelet.loc["2024-10-28"] == 1000
    assert chatelet.loc["2024-11-03"] == 1000
    assert chatelet.loc["2024-11-05"] == 2000
    assert report["stations"]["stations_with_ridership"] == 3
    assert report["coverage"]["date_gaps"] == []

    stations = pd.read_parquet(out / "stations.parquet").set_index("zdc_id")
    assert stations.loc[100, "first_day"] == pd.Timestamp("2024-10-28")
    calendar = pd.read_parquet(out / "calendar.parquet").set_index("date")
    assert calendar.loc["2024-11-01", "day_type"] == "DIJFP"
    profiles = pd.read_parquet(out / "hourly_profiles.parquet")
    assert profiles["share"].sum() == pytest.approx(1.0)
    assert (out / "metro_stop_times.parquet").exists() and (out / "gate_station_map.parquet").exists()
    assert json.loads((out / "quality_report.json").read_text())["stations"]["entry_match_rate"] == 1.0


def test_build_cli_returns_1_on_quality_failure(monkeypatch):
    def failing_build(refresh=False):
        raise build_module.DataQualityError("station match rate 0.5 < 0.95")

    monkeypatch.setattr(build_module, "build", failing_build)
    monkeypatch.setattr("sys.argv", ["build"])
    assert build_module.main() == 1

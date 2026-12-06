import httpx
import pandas as pd
import pytest

from metro_malin.data import sources
from metro_malin.data.build import DataQualityError, check, coverage_report, match_stations


def gates_frame(rows):
    return pd.DataFrame(rows, columns=["date", "trns", "res", "station_code", "zdc_id", "station_label", "entries"]) \
        .assign(date=lambda d: pd.to_datetime(d["date"]), zdc_id=lambda d: d["zdc_id"].astype("Int64"))


def test_match_stations_reports_coverage():
    stations = pd.DataFrame({"zdc_id": [1, 2, 3], "name": ["Avron", "Nation", "Cluny - La Sorbonne"]})
    gates = gates_frame([
        ("2026-01-05", "100", "110", "44", 1, "AVRON", 100),
        ("2026-01-05", "100", "110", "60", 2, "NATION", 900),
        ("2026-01-05", "100", "110", "1017", 9, "FUNICULAIRE", 10),
    ])
    daily, mapping, report = match_stations(gates, stations)
    assert len(daily) == 2 and len(mapping) == 2
    assert report["stations_without_ridership"] == ["Cluny - La Sorbonne"]
    assert report["entry_match_rate"] == pytest.approx(1000 / 1010, abs=1e-4)
    assert report["unmatched_gates_top"][0]["station_label"] == "FUNICULAIRE"
    assert report["label_name_mismatches"] == []


def test_coverage_report_finds_gaps():
    daily = pd.DataFrame({"date": pd.to_datetime(["2019-12-30", "2019-12-31", "2022-01-01", "2022-01-03"]),
                          "zdc_id": [1, 1, 1, 1]})
    gaps = coverage_report(daily)["date_gaps"]
    assert gaps == [
        {"after": "2019-12-31", "before": "2022-01-01", "missing_days": 731},
        {"after": "2022-01-01", "before": "2022-01-03", "missing_days": 1},
    ]


def good_report(**overrides):
    report = {
        "stations": {"station_match_rate": 0.99, "entry_match_rate": 0.99},
        "coverage": {"date_gaps": [{"after": "2019-12-31", "before": "2022-01-01", "missing_days": 731}]},
    }
    for key, value in overrides.items():
        section, field = key.split("__")
        report[section][field] = value
    return report


def test_check_accepts_the_planned_covid_gap():
    check(good_report())


@pytest.mark.parametrize("override, message", [
    ({"stations__station_match_rate": 0.5}, "station match rate"),
    ({"stations__entry_match_rate": 0.5}, "entry match rate"),
    ({"coverage__date_gaps": [{"after": "2024-03-01", "before": "2024-03-05", "missing_days": 3}]}, "date gaps"),
])
def test_check_rejects_broken_datasets(override, message):
    with pytest.raises(DataQualityError, match=message):
        check(good_report(**override))


def test_stream_to_writes_atomically(tmp_path):
    def handler(request):
        return httpx.Response(200, content=b"x" * 3000)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        target = sources._stream_to(client, "https://example.org/f.zip", tmp_path / "raw" / "f.zip")
    assert target.read_bytes() == b"x" * 3000
    assert not (tmp_path / "raw" / "f.zip.part").exists()


def test_stream_to_leaves_no_file_on_http_error(tmp_path):
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as client:
        with pytest.raises(httpx.HTTPStatusError):
            sources._stream_to(client, "https://example.org/f.zip", tmp_path / "f.zip")
    assert not (tmp_path / "f.zip").exists()


def test_archive_download_fails_when_a_year_is_not_published(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "VALIDATION_ARCHIVE_YEARS", (2019, 2030))
    payload = {"results": [{"annee": "2019", "reseau_ferre": {"url": "https://example.org/2019.zip"}}]}
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload))) as client:
        with pytest.raises(RuntimeError, match="2030"):
            sources.download_validation_archives(client, tmp_path)


def test_downloads_reuse_existing_files(tmp_path):
    (tmp_path / "gtfs").mkdir()
    existing = tmp_path / "gtfs" / "IDFM-gtfs.zip"
    existing.write_bytes(b"cached")

    def fail(request):
        raise AssertionError("no request expected")

    with httpx.Client(transport=httpx.MockTransport(fail)) as client:
        assert sources.download_gtfs(client, tmp_path) == existing
    assert existing.read_bytes() == b"cached"

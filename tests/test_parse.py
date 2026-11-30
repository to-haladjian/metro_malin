from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from metro_malin.collect.prim import parse_datetime, parse_disruptions, strip_html
from tests.conftest import FIXTURES, load_fixture

PARIS = ZoneInfo("Europe/Paris")


def by_id(records):
    return {r.id: r for r in records}


def test_parse_joins_lines_to_disruptions(sample_payload):
    records = by_id(parse_disruptions(sample_payload))

    assert set(records) == {"d-metro-13-interruption", "d-rer-a-travaux", "d-sans-ligne"}
    metro = records["d-metro-13-interruption"]
    assert [line.short_name for line in metro.impacted_lines] == ["13"]
    assert metro.modes == {"Metro"}
    # A stop listed twice is kept once.
    assert [o.name for o in metro.impacted_lines[0].objects] == ["Saint-Denis Université", "Basilique de Saint-Denis"]
    assert metro.impacted_lines[0].objects[0].type == "stop_point"
    assert records["d-rer-a-travaux"].impacted_lines[0].objects[0].type == "line"
    assert records["d-sans-ligne"].impacted_lines == []


def test_parse_cleans_text_and_dates(sample_payload):
    metro = by_id(parse_disruptions(sample_payload))["d-metro-13-interruption"]

    assert "<" not in metro.message and "d'un incident" in metro.message
    assert metro.short_message == "Trafic interrompu"
    assert metro.application_periods[0].begin == datetime(2026, 11, 30, 7, 0, tzinfo=PARIS)
    assert metro.last_update == datetime(2026, 11, 30, 7, 12, 30, tzinfo=PARIS)
    assert metro.raw["cause"] == "PERTURBATION"


def test_parse_tolerates_bad_or_missing_dates(sample_payload):
    info = by_id(parse_disruptions(sample_payload))["d-sans-ligne"]
    assert info.application_periods[0].begin is None
    assert info.application_periods[0].end is None
    assert info.last_update is None
    assert info.message is None


def test_parse_accepts_snake_case_keys():
    payload = {
        "disruptions": [{"id": "x", "application_periods": [{"begin": "20261201T080000"}], "last_update": None}],
        "lines": [{"id": "L1", "short_name": "1", "mode": "Metro",
                   "impacted_objects": [{"type": "line", "id": "L1", "disruption_ids": ["x"]}]}],
    }
    record = parse_disruptions(payload)[0]
    assert record.impacted_lines[0].short_name == "1"
    assert record.application_periods[0].begin.hour == 8


def test_parse_rejects_unexpected_payload():
    with pytest.raises(ValueError, match="disruptions"):
        parse_disruptions({"error": "quota"})


@pytest.mark.parametrize("value, expected", [
    ("20261130T060000", datetime(2026, 11, 30, 6, 0, tzinfo=PARIS)),
    ("2026-11-30T06:00:00+00:00", datetime(2026, 11, 30, 6, 0, tzinfo=ZoneInfo("UTC"))),
    ("", None),
    (None, None),
])
def test_parse_datetime(value, expected):
    assert parse_datetime(value) == expected


def test_strip_html():
    assert strip_html("<p>A&amp;B<br>C</p>") == "A&B C"
    assert strip_html("   ") is None


@pytest.mark.skipif(not (FIXTURES / "disruptions_real.json").exists(), reason="no real PRIM capture yet")
def test_real_capture_is_parsed_and_linked():
    """Guard on the real format: every disruption has an id, dates parse, metro lines are linked."""
    records = parse_disruptions(load_fixture("disruptions_real.json"))
    assert records
    assert all(r.impacted_lines for r in records)
    assert all(p.begin is not None for r in records for p in r.application_periods)
    assert any("Metro" in r.modes for r in records)

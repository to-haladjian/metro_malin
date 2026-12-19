"""API on the toy network of test_graph_route, with a fake live feed and a fixed clock."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from metro_malin.api.app import create_app
from metro_malin.api.resources import STILL_PUBLISHED, LiveFeed, Resources, applies_at, database_source, load_resources
from metro_malin.graph.route import Network
from tests.test_graph_replay import PLATFORMS, record
from tests.test_graph_route import toy_tables

PARIS = ZoneInfo("Europe/Paris")
NOW = datetime(2026, 12, 8, 8, 0, tzinfo=PARIS)
DAY = pd.Timestamp("2026-12-08")


def toy_resources(feed_records=None, with_forecast=True) -> Resources:
    edges, headways, stations = toy_tables()
    stations = stations.assign(lines=["A|B", "A", "A", "A|B", "B|C", "C"],
                               lat=[48.86, 48.865, 48.87, 48.875, 48.85, 48.84],
                               lon=[2.30, 2.32, 2.34, 2.36, 2.33, 2.35])
    resources = Resources(Network.from_tables(edges, headways, stations), stations, PLATFORMS)
    if with_forecast:
        resources.forecast = pd.DataFrame({"date": DAY, "zdc_id": range(1, 7), "day_type": "JOHV",
                                           "p50": [1200.0, 2400, 2400, 1200, 1200, 1200], "p90": 3000.0,
                                           "p50_strike": 250.0})
        resources.profiles = pd.DataFrame({"zdc_id": z, "day_type": "JOHV", "hour": h, "share": 1 / 24}
                                          for z in range(1, 6) for h in range(24))
        resources.peaks = pd.Series(100.0, index=range(1, 7))
        resources.forecast_meta = {"cutoff": "2026-06-30"}
    if feed_records is not None:
        resources.feed = LiveFeed(lambda since: [r for r in feed_records if r["last_seen_at"] >= since])
    return resources


@pytest.fixture
def client_for():
    def make(resources: Resources) -> TestClient:
        return TestClient(create_app(lambda: resources, now=lambda: NOW))
    return make


@pytest.fixture
def client(client_for):
    seen = NOW.astimezone(timezone.utc) - timedelta(minutes=10)
    feed = [record("Trafic interrompu", stations=[2, 3], last_seen_at=seen),
            record("Information", line="B", last_seen_at=seen),
            record("Trafic perturbé", line="C", last_seen_at=seen - timedelta(hours=3))]  # no longer published
    with client_for(toy_resources(feed)) as test_client:
        yield test_client


def test_health_reports_what_is_loaded(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "stations": 6, "graph_nodes": 9,
                               "forecast_period": ["2026-12-08", "2026-12-08"], "forecast_cutoff": "2026-06-30",
                               "live_disruptions": True}
    assert float(response.headers["X-Process-Time-Ms"]) >= 0


def test_station_search_ignores_accents_and_case(client):
    assert [s["name"] for s in client.get("/stations", params={"q": "s1"}).json()] == ["S1"]
    assert len(client.get("/stations").json()) == 6
    assert client.get("/stations", params={"limit": 2}).json()[0]["lines"] == ["A", "B"]


def test_station_forecast_gives_daily_and_hourly_crowding(client):
    body = client.get("/stations/2/forecast", params={"date": "2026-12-08"}).json()

    assert body["station"]["name"] == "S2"
    assert (body["entries_p50"], body["entries_p90"], body["entries_if_strike"]) == (2400, 3000, 250)
    assert len(body["hourly"]) == 24
    assert body["hourly"][8] == {"hour": 8, "entries": 100, "crowding_index": 1.0}


def test_station_without_profile_uses_the_network_average(client):
    body = client.get("/stations/6/forecast", params={"date": "2026-12-08"}).json()
    assert body["hourly"][8]["entries"] == 50


def test_forecast_errors(client):
    assert client.get("/stations/99/forecast", params={"date": "2026-12-08"}).status_code == 404
    response = client.get("/stations/2/forecast", params={"date": "2027-12-08"})
    assert response.status_code == 404
    assert "forecast period 2026-12-08 to 2026-12-08" in response.json()["detail"]


def test_route_time_only_and_crowd_aware(client):
    base = {"origin": 1, "destination": 4, "depart_at": "2026-12-08T08:00:00"}

    fast = client.post("/route", json=base).json()
    quiet = client.post("/route", json={**base, "crowd_aversion": 2}).json()

    assert fast["routes"][0]["lines"] == ["A"]
    assert fast["routes"][0]["legs"][0]["from_station"]["name"] == "S1"
    assert fast["crowding"] == {"used": True, "scenario": "p50", "reason": None}
    assert quiet["routes"][0]["lines"] == ["B"]  # stations 2 and 3 are twice as busy
    assert fast["routes"][0]["crowd_exposure"] > quiet["routes"][0]["crowd_exposure"]


def test_route_with_a_given_disruption(client):
    body = {"origin": 1, "destination": 4, "depart_at": "2026-12-08T08:00:00",
            "disruptions": [{"line": "A", "effect": "interrupted", "from_station": 2, "to_station": 3}]}

    response = client.post("/route", json=body).json()

    assert all("A" not in route["lines"] for route in response["routes"])
    assert response["disruptions_applied"][0]["scope"] == "segment"
    assert [s["name"] for s in response["disruptions_applied"][0]["stations"]] == ["S2", "S3"]


def test_route_with_live_disruptions(client):
    response = client.post("/route", json={"origin": 1, "destination": 4, "live_disruptions": True}).json()

    assert [d["line"] for d in response["disruptions_applied"]] == ["A"]  # the stale and the informative are left out
    assert response["routes"][0]["lines"] == ["B"]
    assert response["depart_at"].startswith("2026-12-08T08:00:00")


def test_route_without_any_metro_route(client):
    late = client.post("/route", json={"origin": 1, "destination": 6, "depart_at": "2026-12-08T23:30:00"}).json()
    assert late["routes"] == []
    assert late["no_route_reason"].startswith("no metro route")


@pytest.mark.parametrize(
    "body, status",
    [({"origin": 1, "destination": 1}, 422), ({"origin": 1, "destination": 99}, 404),
     ({"origin": 1, "destination": 4, "disruptions": [{"line": "Z", "effect": "interrupted"}]}, 422),
     ({"origin": 1, "destination": 4, "disruptions": [{"line": "A", "effect": "slowed", "from_station": 2}]}, 422),
     ({"origin": 1, "destination": 4, "crowd_aversion": -1}, 422), ({"origin": 1, "destination": 4, "k": 9}, 422)],
)
def test_route_rejects_bad_requests(client, body, status):
    assert client.post("/route", json=body).status_code == status


def test_live_disruption_list(client):
    body = client.get("/disruptions").json()
    assert [(d["line"], d["effect"], d["scope"]) for d in body["disruptions"]] == [("A", "interrupted", "segment")]
    assert body["disruptions"][0]["placed_by"] == "prim"  # its text names no station: structured fields
    assert body["not_placed"] == 1  # "Information" has no effect on service
    later = client.get("/disruptions", params={"at": "2026-12-09T08:00:00"}).json()
    assert later["disruptions"]  # no application period: applies whenever


def test_without_forecast_or_feed(client_for):
    with client_for(toy_resources(feed_records=None, with_forecast=False)) as plain:
        assert plain.get("/disruptions").status_code == 503
        assert plain.post("/route", json={"origin": 1, "destination": 4, "live_disruptions": True}).status_code == 503
        route = plain.post("/route", json={"origin": 1, "destination": 4, "depart_at": "2026-12-08T08:00:00"}).json()
        assert route["crowding"] == {"used": False, "scenario": "p50", "reason": "no forecast loaded"}
        assert plain.get("/stations/2/forecast", params={"date": "2026-12-08"}).status_code == 503
        assert plain.get("/health").json()["forecast_period"] is None


def test_route_outside_the_forecast_period_ignores_crowding(client):
    body = client.post("/route", json={"origin": 1, "destination": 4, "depart_at": "2027-03-02T08:00:00"}).json()
    assert body["crowding"]["used"] is False
    assert body["crowding"]["reason"] == "departure date outside the forecast period"
    assert body["routes"]


def test_applies_at_follows_the_periods():
    at = NOW
    assert applies_at({"application_periods": []}, at)
    assert applies_at({"application_periods": [{"begin": "20261208T060000", "end": "20261208T100000"}]}, at)
    assert not applies_at({"application_periods": [{"begin": "20261209T060000", "end": "20261209T100000"}]}, at)


def test_live_feed_is_cached_for_a_minute():
    calls = []
    ticks = iter([0.0, 30.0, 61.0, 61.0])
    feed = LiveFeed(lambda since: calls.append(since) or [], clock=lambda: next(ticks))
    feed.records(NOW)
    feed.records(NOW)
    feed.records(NOW)
    assert calls == [NOW - STILL_PUBLISHED, NOW - STILL_PUBLISHED]


def test_load_resources_from_processed_tables(tmp_path, monkeypatch):
    edges, headways, stations = toy_tables()
    stations.assign(lines="A", lat=48.85, lon=2.35).to_parquet(tmp_path / "stations.parquet")
    edges.to_parquet(tmp_path / "metro_edges.parquet")
    headways.to_parquet(tmp_path / "metro_headways.parquet")
    platforms = pd.DataFrame({"stop_id": ["IDFM:1"], "zdc_id": [1], "line": ["A"]})
    platforms.to_parquet(tmp_path / "metro_stop_times.parquet")
    monkeypatch.setattr("metro_malin.api.resources.optional_env", lambda name: None)

    resources = load_resources(tmp_path)

    assert resources.forecast is None and resources.feed is None
    assert resources.platforms == {"IDFM:1": (1, "A")}
    assert database_source() is None

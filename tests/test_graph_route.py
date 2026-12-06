"""Routing and disruptions on a 6-station toy network.

    line A: 1 - 2 - 3 - 4        2 min between stations
    line B: 1 - 5 - 4            3.5 min between stations
    line C: 5 - 6                2 min, no service after 22:59
    transfers: B <-> C at 5 (3 min), A <-> B at 4 (3 min)
    12 departures per hour everywhere: 2.5 min average wait
"""

from datetime import datetime, timezone

import networkx as nx
import pandas as pd
import pytest

from metro_malin.graph.disruptions import (
    DisruptionMappingError,
    GraphChanges,
    LineDisruption,
    affected_part,
    changes_for,
)
from metro_malin.graph.route import Network, NoRouteError, service_slot, waiting_minutes

WEEKDAY_8AM = datetime(2026, 12, 8, 8, 0)
LINES = {"A": ([1, 2, 3, 4], 2.0), "B": ([1, 5, 4], 3.5), "C": ([5, 6], 2.0)}


def toy_tables() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    edges = []
    for line, (stations, minutes) in LINES.items():
        for a, b in zip(stations, stations[1:]):
            for u, v in ((a, b), (b, a)):
                edges.append({"kind": "ride", "from_zdc": u, "from_line": line, "to_zdc": v, "to_line": line,
                              "line": line, "minutes": minutes, "trips": 100, "source": "gtfs"})
    for zdc, a, b in ((5, "B", "C"), (4, "A", "B")):
        for x, y in ((a, b), (b, a)):
            edges.append({"kind": "transfer", "from_zdc": zdc, "from_line": x, "to_zdc": zdc, "to_line": y,
                          "line": None, "minutes": 3.0, "trips": 0, "source": "gtfs"})
    headways = pd.DataFrame(
        {"day_type": day_type, "line": line, "zdc_id": zdc, "direction_id": "0", "hour": hour, "departures": 12}
        for day_type in ("weekday", "saturday", "sunday")
        for line, (stations, _) in LINES.items()
        for zdc in stations
        for hour in range(5, 23 if line == "C" else 25)
    )
    stations = pd.DataFrame({"zdc_id": range(1, 7), "name": [f"S{i}" for i in range(1, 7)]})
    return pd.DataFrame(edges), headways, stations


@pytest.fixture
def network() -> Network:
    return Network.from_tables(*toy_tables())


def test_fastest_route_is_one_leg_on_line_a(network):
    best = network.plan(1, 4, WEEKDAY_8AM)[0]

    assert best.lines == ("A",)
    (leg,) = best.legs
    assert (leg.from_name, leg.to_name, leg.stops) == ("S1", "S4", 3)
    assert leg.minutes == pytest.approx(6.0)
    assert leg.wait_minutes == pytest.approx(2.5)
    assert best.total_minutes == pytest.approx(8.5)
    assert best.transfers == 0


def test_alternatives_have_distinct_lines_and_are_ranked(network):
    routes = network.plan(1, 4, WEEKDAY_8AM, k=3)

    assert [route.lines for route in routes][:2] == [("A",), ("B",)]
    assert len({route.lines for route in routes}) == len(routes)
    assert [route.cost for route in routes] == sorted(route.cost for route in routes)


def test_transfer_route_counts_walk_wait_and_penalty(network):
    route = network.plan(1, 6, WEEKDAY_8AM, transfer_penalty=2.0)[0]

    assert route.lines == ("B", "C")
    assert [leg.kind for leg in route.legs] == ["ride", "walk", "ride"]
    assert route.transfers == 1
    assert route.walk_minutes == pytest.approx(3.0)
    assert route.wait_minutes == pytest.approx(5.0)
    assert route.total_minutes == pytest.approx(2.5 + 3.5 + 3.0 + 2.5 + 2.0)
    assert route.cost == pytest.approx(route.total_minutes + 2.0)


def test_crowd_aversion_trades_time_for_a_quieter_route(network):
    crowded = {2: 1.0, 3: 1.0}

    fast = network.plan(1, 4, WEEKDAY_8AM, crowding=crowded)[0]
    quiet = network.plan(1, 4, WEEKDAY_8AM, crowding=crowded, crowd_aversion=1.0)[0]

    assert fast.lines == ("A",)
    # Rides 1-2, 2-3, 3-4 at mean crowding 0.5, 1 and 0.5, 2 minutes each; waiting at 1 is not crowded.
    assert fast.crowd_exposure == pytest.approx(2 * 0.5 + 2 * 1.0 + 2 * 0.5)
    assert quiet.lines == ("B",)
    assert quiet.crowd_exposure == 0.0
    assert network.plan(1, 4, WEEKDAY_8AM)[0].crowd_exposure == 0.0


@pytest.mark.parametrize(
    "disruption",
    [
        LineDisruption("A", "interrupted", from_zdc=2, to_zdc=3),
        LineDisruption("A", "interrupted", station_zdc=3),
        LineDisruption("A", "slowed"),
        LineDisruption("A", "reduced_service"),
    ],
)
def test_a_disruption_on_line_a_sends_the_traveller_to_line_b(network, disruption):
    assert network.plan(1, 4, WEEKDAY_8AM, disruptions=[disruption])[0].lines == ("B",)


def test_interruption_removes_every_route_through_the_segment(network):
    routes = network.plan(1, 4, WEEKDAY_8AM, disruptions=[LineDisruption("A", "interrupted", from_zdc=2, to_zdc=3)])

    assert all("A" not in route.lines for route in routes)


def test_a_station_not_served_is_passed_through_but_not_used(network):
    closed = [LineDisruption("B", "not_served", station_zdc=5), LineDisruption("A", "interrupted")]

    # Trains of line B still run through station 5...
    assert network.plan(1, 4, WEEKDAY_8AM, disruptions=closed)[0].lines == ("B",)
    # ...but nobody can change to line C there, and C is the only way to station 6.
    with pytest.raises(NoRouteError):
        network.plan(1, 6, WEEKDAY_8AM, disruptions=closed)


def test_no_route_when_a_line_is_not_running(network):
    with pytest.raises(NoRouteError):
        network.plan(1, 6, datetime(2026, 12, 8, 23, 30))
    assert network.plan(1, 4, datetime(2026, 12, 8, 23, 30))[0].lines == ("A",)


def test_invalid_requests(network):
    with pytest.raises(ValueError, match="same station"):
        network.plan(1, 1, WEEKDAY_8AM)
    with pytest.raises(ValueError, match="unknown metro station"):
        network.plan(1, 99, WEEKDAY_8AM)


@pytest.mark.parametrize(
    "when, expected",
    [
        (datetime(2026, 12, 8, 8, 30), ("2026-12-08", "weekday", 8)),
        (datetime(2026, 12, 9, 1, 30), ("2026-12-08", "weekday", 25)),  # night of Tuesday to Wednesday
        (datetime(2026, 12, 12, 14, 0), ("2026-12-12", "saturday", 14)),
        (datetime(2026, 12, 25, 10, 0), ("2026-12-25", "sunday", 10)),  # Christmas: Sunday service
        (datetime(2026, 12, 8, 7, 0, tzinfo=timezone.utc), ("2026-12-08", "weekday", 8)),  # UTC -> Paris
    ],
)
def test_service_slot(when, expected):
    service_day, day_type, hour = service_slot(when)
    assert (service_day.isoformat(), day_type, hour) == expected


def test_waiting_minutes_takes_the_median_over_directions():
    headways = pd.DataFrame(
        {"day_type": "weekday", "line": "A", "zdc_id": 1, "direction_id": ["0", "1"], "hour": 8, "departures": [10, 30]}
    )
    assert waiting_minutes(headways, "weekday", 8) == {(1, "A"): pytest.approx((3.0 + 1.0) / 2)}
    assert waiting_minutes(headways, "weekday", 9) == {}


def test_affected_part_of_a_segment_covers_both_directions(network):
    nodes, edges = affected_part(network.graph, LineDisruption("A", "interrupted", from_zdc=3, to_zdc=1))

    assert nodes == {(1, "A"), (2, "A"), (3, "A")}
    assert ((1, "A"), (2, "A")) in edges and ((2, "A"), (1, "A")) in edges
    assert ((3, "A"), (4, "A")) not in edges


@pytest.mark.parametrize(
    "disruption, message",
    [
        (LineDisruption("Z", "interrupted"), "unknown metro line"),
        (LineDisruption("A", "interrupted", from_zdc=1, to_zdc=6), "no segment"),
        (LineDisruption("A", "not_served", station_zdc=6), "does not serve"),
        (LineDisruption("A", "interrupted", from_zdc=1), "needs both ends"),
    ],
)
def test_disruptions_that_cannot_be_placed(network, disruption, message):
    with pytest.raises(DisruptionMappingError, match=message):
        changes_for(network.graph, [disruption])


def test_merged_changes_keep_the_strongest_factor():
    graph = nx.DiGraph([((1, "A"), (2, "A"))], kind="ride")
    nx.set_edge_attributes(graph, "ride", "kind")
    changes = changes_for(graph, [LineDisruption("A", "disrupted"), LineDisruption("A", "slowed")])

    assert changes.ride_factor[((1, "A"), (2, "A"))] == 1.5
    assert changes.wait_factor[(1, "A")] == 2.0
    assert GraphChanges().blocked == set()

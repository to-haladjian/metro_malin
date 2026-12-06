"""Placing PRIM disruptions on the graph and replaying them, on the toy network of test_graph_route."""

import random
from datetime import datetime, timezone

import pandas as pd
import pytest
from sqlalchemy.orm import Session

from metro_malin.collect.prim import parse_disruptions
from metro_malin.collect.store import init_db, upsert_disruptions
from metro_malin.graph.disruptions import DisruptionMappingError, LineDisruption, changes_for
from metro_malin.graph.prim_disruptions import effect_of, place, platform_index, replay_moment
from metro_malin.graph.replay import (
    CROWD_AVERSIONS,
    bootstrap,
    build_report,
    compare,
    load_records,
    replay,
    replay_one,
    select_disruptions,
    summarize,
    touches,
)
from metro_malin.graph.route import Network
from tests.test_graph_route import toy_tables

SEEN = datetime(2026, 12, 8, 7, 0, tzinfo=timezone.utc)  # 08:00 in Paris
# Two platforms (one per direction) for each station of each line, as PRIM lists them.
LINE_STATIONS = {"A": [1, 2, 3, 4], "B": [1, 5, 4], "C": [5, 6]}
PLATFORMS = {f"IDFM:{zdc}{line}{d}": (zdc, line) for line, zdcs in LINE_STATIONS.items() for zdc in zdcs for d in "01"}


@pytest.fixture(scope="module")
def network() -> Network:
    return Network.from_tables(*toy_tables())


def record(short_message, line="A", stations=(), mode="Metro", periods=None, **extra) -> dict:
    objects = [{"type": "line", "id": f"line:{line}", "name": line}]
    objects += [{"type": "stop_point", "id": f"stop_point:IDFM:{zdc}{line}{d}", "name": str(zdc)}
                for zdc in stations for d in "01"]
    return {"id": f"d-{short_message}-{line}-{stations}", "cause": "PERTURBATION", "short_message": short_message,
            "title": f"Métro {line} : x - {short_message}", "message": "texte",
            "impacted_lines": [{"short_name": line, "mode": mode, "objects": objects}],
            "application_periods": periods or [], "first_seen_at": SEEN, **extra}


@pytest.mark.parametrize(
    "label, expected",
    [("Trafic interrompu", "interrupted"), ("Arrêts non desservis", "not_served"),
     ("Station fermée (sans correspondances)", "not_served"), ("Trains stationnent", "train_held"),
     ("Stationnement prolongé", "train_held"), ("Vitesse réduite", "slowed"), ("Trafic très perturbé", "disrupted"),
     ("Reprise progressive / trafic reste perturbé", "disrupted"), ("Information", None), (None, None)],
)
def test_effect_of(label, expected):
    assert effect_of(label) == expected


def test_platform_index_maps_platforms_to_station_and_line():
    stop_times = pd.DataFrame({"stop_id": ["IDFM:1", "IDFM:1", "IDFM:2"], "zdc_id": [10, 10, 20], "line": "4"})
    assert platform_index(stop_times) == {"IDFM:1": (10, "4"), "IDFM:2": (20, "4")}


def test_place_whole_line_station_and_segment(network):
    whole = place(record("Trafic perturbé"), PLATFORMS, network.graph)[0]
    station = place(record("Train stationne", stations=[2]), PLATFORMS, network.graph)[0]
    segment = place(record("Trafic interrompu", stations=[3, 1, 2]), PLATFORMS, network.graph)[0]

    assert whole.disruption == LineDisruption("A", "disrupted")
    assert station.disruption == LineDisruption("A", "train_held", station_zdc=2)
    assert segment.disruption == LineDisruption("A", "interrupted", from_zdc=1, to_zdc=3)
    assert segment.stations == (1, 2, 3)


def test_place_ignores_platforms_of_other_lines_and_other_modes(network):
    mixed = record("Trafic interrompu", stations=[2, 3])
    mixed["impacted_lines"][0]["objects"].append({"type": "stop_point", "id": "stop_point:IDFM:5B0", "name": "5"})
    mixed["impacted_lines"].append({"short_name": "64", "mode": "Bus", "objects": []})

    (placed,) = place(mixed, PLATFORMS, network.graph)

    assert placed.stations == (2, 3)


@pytest.mark.parametrize(
    "bad, message",
    [(record("Information"), "no effect"), (record("Trafic perturbé", mode="Bus"), "no metro line"),
     (record("Trafic perturbé", line="Z"), "unknown metro line")],
)
def test_place_refuses_what_cannot_be_placed(network, bad, message):
    with pytest.raises(DisruptionMappingError, match=message):
        place(bad, PLATFORMS, network.graph)


def test_replay_moment_waits_for_planned_works():
    later = [{"begin": "20261213T220000", "end": "20261214T050000"}]
    earlier = [{"begin": "20261201T000000", "end": "20261231T000000"}]
    assert replay_moment(SEEN, later).isoformat() == "2026-12-13T22:00:00+01:00"
    assert replay_moment(SEEN, earlier) == SEEN
    assert replay_moment(SEEN, []) == SEEN


def test_touches(network):
    when = datetime(2026, 12, 8, 8, 0)
    route_a = network.plan(1, 4, when, k=1)[0]
    route_bc = network.plan(1, 6, when, k=1)[0]

    assert touches(route_a, changes_for(network.graph, [LineDisruption("A", "interrupted", from_zdc=2, to_zdc=3)]))
    assert touches(route_a, changes_for(network.graph, [LineDisruption("A", "slowed")]))
    assert not touches(route_a, changes_for(network.graph, [LineDisruption("C", "interrupted")]))
    # Changing from B to C at 5 uses station 5; riding through it on B would not.
    assert touches(route_bc, changes_for(network.graph, [LineDisruption("B", "not_served", station_zdc=5)]))
    assert not touches(route_a, changes_for(network.graph, [LineDisruption("B", "not_served", station_zdc=5)]))


def test_compare_an_interruption(network):
    item = place(record("Trafic interrompu", stations=[2, 3]), PLATFORMS, network.graph)[0]
    changes = changes_for(network.graph, [item.disruption])
    usual = network.plan(1, 4, item.moment, k=1)[0]

    rows = {row["strategy"]: row for row in compare(network, item, changes, {}, usual)}

    assert rows["ignore"]["cut"] is True
    assert rows["fastest"]["lines"] == "B"
    assert set(rows) == {"ignore", "fastest", *(f"quiet_{a:g}" for a in CROWD_AVERSIONS)}


def test_compare_a_slowdown_costs_the_usual_route_more(network):
    item = place(record("Vitesse réduite"), PLATFORMS, network.graph)[0]
    changes = changes_for(network.graph, [item.disruption])
    usual = network.plan(1, 4, item.moment, k=1)[0]

    rows = {row["strategy"]: row for row in compare(network, item, changes, {2: 1.0, 3: 1.0}, usual)}

    assert rows["ignore"]["cut"] is False
    assert rows["ignore"]["minutes"] == pytest.approx(2.5 + 6 * 1.5)
    assert rows["fastest"]["lines"] == "B"


def test_replay_draws_trips_through_the_disruption(network):
    item = place(record("Trafic interrompu", stations=[2, 3]), PLATFORMS, network.graph)[0]

    rows = pd.DataFrame(replay_one(network, item, {}, random.Random(0)))

    assert rows["trip"].nunique() >= 1
    assert (rows.loc[rows["strategy"] == "ignore", "cut"]).all()


def test_select_summarize_and_report(network):
    records = [record("Trafic interrompu", stations=[2, 3]), record("Vitesse réduite"), record("Information"),
               record("Trafic perturbé", periods=[{"begin": "20300101T000000"}])]
    horizon = (pd.Timestamp("2026-12-01"), pd.Timestamp("2026-12-31"))

    placed, selection = select_disruptions(records, PLATFORMS, network, horizon)

    assert len(placed) == 2
    assert selection["not_placed"] == {"no effect on service in the short label": 1, "outside the forecast period": 1}
    assert selection["collected_until"] == SEEN.isoformat()

    forecast = pd.DataFrame({"date": pd.Timestamp("2026-12-08"), "zdc_id": range(1, 7), "day_type": "JOHV",
                             "p50": 1000.0, "p90": 1200.0, "p50_strike": 200.0})
    profiles = pd.DataFrame({"zdc_id": z, "day_type": "JOHV", "hour": h, "share": 1 / 24}
                            for z in range(1, 7) for h in range(24))
    peaks = pd.Series(1000 / 12, index=range(1, 7))
    rows = replay(network, placed, forecast, profiles, peaks)
    report = build_report(rows, selection)

    overall = report["overall"]
    assert overall["disruptions"] == 2
    assert 0 < overall["ignore_cut_share"] < 1
    assert set(overall["crowd_aversion"]) == {f"{a:g}" for a in CROWD_AVERSIONS}
    assert set(report["by_effect"]) == {"interrupted", "slowed"}
    assert summarize(rows)["trips"] == rows["trip"].nunique()
    low, high = bootstrap(rows, samples=50)["ignore_cut_share"]
    assert 0 <= low <= high <= 1


def test_load_records_keeps_metro_disruptions(engine, sample_payload):
    init_db(engine)
    with Session(engine) as session, session.begin():
        upsert_disruptions(session, parse_disruptions(sample_payload), seen_at=SEEN)

    records = load_records(engine)

    assert records
    assert all(any(line["mode"] == "Metro" for line in r["impacted_lines"]) for r in records)
    assert {"id", "short_message", "impacted_lines", "application_periods", "first_seen_at"} <= set(records[0])

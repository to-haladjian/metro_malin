import json
import zipfile
from datetime import date

import networkx as nx
import pandas as pd
import pytest

from metro_malin.graph import build as build_module
from metro_malin.graph.build import (
    DEFAULT_TRANSFER_MIN,
    GraphBuildError,
    active_services,
    build,
    build_tables,
    check,
    day_type,
    headways,
    legs,
    reference_days,
    ride_edges,
    to_graph,
    to_seconds,
    transfer_edges,
)

# Feed window: Monday 7 to Sunday 13 December 2026.
CALENDAR = pd.DataFrame(
    [
        # service, mon..sun, start, end
        ["WK", "1", "1", "1", "1", "1", "0", "0", "20261207", "20261213"],
        ["SA", "0", "0", "0", "0", "0", "1", "0", "20261207", "20261213"],
        ["SU", "0", "0", "0", "0", "0", "0", "1", "20261207", "20261213"],
    ],
    columns=["service_id", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
             "start_date", "end_date"],
)
# Wednesday 9: works, the weekday service is replaced by a reduced one.
CALENDAR_DATES = pd.DataFrame(
    [["WK", "20261209", "2"], ["WORKS", "20261209", "1"]], columns=["service_id", "date", "exception_type"]
)


def trip(trip_id, service, line, direction, stations, start="08:00:00", step_s=120):
    h, m, s = (int(x) for x in start.split(":"))
    t0 = h * 3600 + m * 60 + s
    rows = []
    for i, zdc in enumerate(stations):
        t = t0 + i * step_s
        hms = f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}"
        rows.append({"trip_id": trip_id, "arrival_time": hms, "departure_time": hms,
                     "stop_id": f"P{zdc}{line}{direction}", "stop_sequence": i, "route_id": f"R{line}",
                     "service_id": service, "direction_id": direction, "line": line, "zdc_id": zdc})
    return rows


def toy_stop_times() -> pd.DataFrame:
    rows = []
    for service, n in (("WK", 6), ("SA", 5), ("SU", 5), ("WORKS", 1)):
        for k in range(n):
            start = f"08:{10 * k:02d}:00"
            rows += trip(f"{service}-A0-{k}", service, "A", "0", [1, 2, 3], start)
            rows += trip(f"{service}-A1-{k}", service, "A", "1", [3, 2, 1], start)
            rows += trip(f"{service}-B0-{k}", service, "B", "0", [2, 4], start, step_s=180)
            rows += trip(f"{service}-B1-{k}", service, "B", "1", [4, 2], start, step_s=180)
    # A late weekday trip past midnight, and a one-off trip skipping station 2.
    rows += trip("WK-late", "WK", "A", "0", [1, 2, 3], "25:10:00")
    rows += trip("WK-skip", "WK", "A", "0", [1, 3], "09:00:00", step_s=300)
    return pd.DataFrame(rows)


TRANSFERS = pd.DataFrame(
    [["P2A0", "P2B0", "2", "180"], ["P2B1", "P2A1", "2", "240"], ["P9X0", "P2A0", "2", "60"]],
    columns=["from_stop_id", "to_stop_id", "transfer_type", "min_transfer_time"],
)


@pytest.mark.parametrize(
    "day, expected",
    [(date(2026, 12, 8), "weekday"), (date(2026, 12, 12), "saturday"), (date(2026, 12, 13), "sunday"),
     (date(2026, 12, 25), "sunday"), (date(2026, 7, 14), "sunday")],
)
def test_day_type(day, expected):
    assert day_type(day) == expected


def test_to_seconds_accepts_service_hours_past_midnight():
    assert to_seconds(pd.Series(["08:00:30", "25:10:00"])).tolist() == [28830, 90600]


def test_active_services_apply_calendar_exceptions():
    assert active_services(CALENDAR, CALENDAR_DATES, date(2026, 12, 8)) == {"WK"}
    assert active_services(CALENDAR, CALENDAR_DATES, date(2026, 12, 9)) == {"WORKS"}
    assert active_services(CALENDAR, CALENDAR_DATES, date(2026, 12, 12)) == {"SA"}
    assert active_services(CALENDAR, CALENDAR_DATES, date(2026, 12, 20)) == set()


def test_reference_days_skip_the_reduced_works_day():
    trips = toy_stop_times().drop_duplicates("trip_id").groupby("service_id").size()

    days = reference_days(CALENDAR, CALENDAR_DATES, trips)

    assert days["saturday"] == date(2026, 12, 12)
    assert days["sunday"] == date(2026, 12, 13)
    assert days["weekday"] != date(2026, 12, 9)
    assert day_type(days["weekday"]) == "weekday"


def test_reference_days_fail_without_a_day_type():
    trips = pd.Series({"WK": 10})
    with pytest.raises(GraphBuildError, match="saturday, sunday"):
        reference_days(CALENDAR, CALENDAR_DATES.iloc[:0], trips)


def test_legs_and_ride_edges():
    weekday = legs(toy_stop_times().query("service_id == 'WK'"))

    rides, rare = ride_edges(weekday)

    edge = rides.set_index(["line", "from_zdc", "to_zdc"]).loc[("A", 1, 2)]
    assert edge["minutes"] == pytest.approx(2.0)
    assert edge["trips"] == 7  # 6 morning trips + the late one
    assert rare[["line", "from_zdc", "to_zdc", "trips"]].to_dict("records") == [
        {"line": "A", "from_zdc": 1, "to_zdc": 3, "trips": 1}
    ]
    assert set(rides["kind"]) == {"ride"}


def test_headways_count_departures_per_service_hour():
    table = headways({"weekday": legs(toy_stop_times().query("service_id == 'WK'"))})

    at_1 = table[(table["line"] == "A") & (table["zdc_id"] == 1) & (table["direction_id"] == "0")]
    assert at_1.set_index("hour")["departures"].to_dict() == {8: 6, 9: 1, 25: 1}
    # A terminus has no departure in the direction ending there.
    assert table[(table["zdc_id"] == 3) & (table["direction_id"] == "0")].empty


def test_transfer_edges_use_gtfs_times_and_fill_missing_pairs():
    platforms = toy_stop_times().drop_duplicates("stop_id")[["stop_id", "zdc_id", "line"]]

    edges, defaults = transfer_edges(TRANSFERS, platforms)

    by_pair = edges.set_index(["from_line", "to_line"])["minutes"]
    assert by_pair[("A", "B")] == pytest.approx(3.0)
    assert by_pair[("B", "A")] == pytest.approx(4.0)
    assert defaults == []  # both directions given by the GTFS
    assert len(edges) == 2  # the transfer from an unknown platform is ignored

    _, filled = transfer_edges(TRANSFERS.iloc[:1], platforms)
    assert filled == [{"from_zdc": 2, "from_line": "B", "to_zdc": 2, "to_line": "A",
                       "minutes": DEFAULT_TRANSFER_MIN, "source": "default"}]


def test_build_tables_and_graph_checks():
    stop_times = toy_stop_times()

    edges, hw, days, report = build_tables(stop_times, CALENDAR, CALENDAR_DATES, TRANSFERS)

    assert set(hw["day_type"]) == {"weekday", "saturday", "sunday"}
    assert report["ride_edges"] == 6 and report["transfer_edges"] == 2
    assert report["rare_ride_edges_dropped"][0]["trips"] == 1
    graph = to_graph(edges)
    stations = pd.DataFrame({"zdc_id": [1, 2, 3, 4], "name": list("abcd")})
    assert check(graph, stations) == {"nodes": 5, "stations": 4, "lines_connected": True,
                                      "strongly_connected": True, "walks_shadowed_by_rides": 0}

    with pytest.raises(GraphBuildError, match="missing"):
        check(graph, pd.DataFrame({"zdc_id": [1, 99]}))
    one_way = nx.DiGraph([((1, "A"), (2, "A"))])
    with pytest.raises(GraphBuildError, match="split"):
        check(one_way, pd.DataFrame({"zdc_id": [1, 2]}))


def test_build_writes_the_tables(tmp_path, monkeypatch):
    stop_times = toy_stop_times()
    stop_times.to_parquet(tmp_path / "metro_stop_times.parquet", index=False)
    pd.DataFrame({"zdc_id": [1, 2, 3, 4], "name": list("abcd")}).to_parquet(tmp_path / "stations.parquet")
    gtfs = tmp_path / "gtfs.zip"
    with zipfile.ZipFile(gtfs, "w") as zf:
        routes = pd.DataFrame({"route_id": ["RA", "RB", "BUS"], "route_short_name": ["A", "B", "64"],
                               "route_type": ["1", "1", "3"], "route_color": ["ffbe00", "0055c8", "ffffff"],
                               "route_text_color": ["000000", "ffffff", "000000"]})
        for name, frame in (("calendar.txt", CALENDAR), ("calendar_dates.txt", CALENDAR_DATES),
                            ("transfers.txt", TRANSFERS), ("routes.txt", routes)):
            zf.writestr(name, frame.to_csv(index=False))

    report = build(tmp_path, gtfs)

    assert report["strongly_connected"]
    assert len(pd.read_parquet(tmp_path / "metro_edges.parquet")) == 8
    assert not pd.read_parquet(tmp_path / "metro_headways.parquet").empty
    assert json.loads((tmp_path / "metro_service_days.json").read_text())["saturday"] == "2026-12-12"
    lines = pd.read_parquet(tmp_path / "metro_lines.parquet")
    assert lines.to_dict("records") == [{"line": "A", "color": "#FFBE00", "text_color": "#000000"},
                                        {"line": "B", "color": "#0055C8", "text_color": "#FFFFFF"}]
    assert set(pd.read_parquet(tmp_path / "metro_platforms.parquet").columns) == {"stop_id", "zdc_id", "line"}

    monkeypatch.setattr("sys.argv", ["build"])
    monkeypatch.setattr(build_module, "build", lambda: report)
    assert build_module.main() == 0
    monkeypatch.setattr(build_module, "build", lambda: (_ for _ in ()).throw(GraphBuildError("broken")))
    assert build_module.main() == 1


def test_a_street_walk_never_replaces_the_ride_between_the_same_nodes():
    edges = pd.DataFrame([
        {"kind": "transfer", "from_zdc": 1, "from_line": "A", "to_zdc": 2, "to_line": "A", "minutes": 8.0},
        {"kind": "ride", "from_zdc": 1, "from_line": "A", "to_zdc": 2, "to_line": "A", "minutes": 1.0},
        {"kind": "ride", "from_zdc": 2, "from_line": "A", "to_zdc": 1, "to_line": "A", "minutes": 1.0},
    ])

    graph = to_graph(edges)

    assert graph.edges[(1, "A"), (2, "A")] == {"kind": "ride", "minutes": 1.0}
    assert graph.graph["walks_shadowed_by_rides"] == 1


def test_check_refuses_a_line_split_into_pieces():
    edges = pd.DataFrame([
        {"kind": kind, "from_zdc": a, "from_line": line_a, "to_zdc": b, "to_line": line_b, "minutes": 1.0}
        for a, b, line_a, line_b, kind in [
            (1, 2, "A", "A", "ride"), (2, 1, "A", "A", "ride"), (3, 4, "A", "A", "ride"), (4, 3, "A", "A", "ride"),
            (2, 3, "A", "A", "transfer"), (3, 2, "A", "A", "transfer"),
        ]
    ])
    with pytest.raises(GraphBuildError, match="line A: its rides form 2 separate pieces"):
        check(to_graph(edges), pd.DataFrame({"zdc_id": [1, 2, 3, 4]}))

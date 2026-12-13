"""Metro network tables for routing: `python -m metro_malin.graph.build`.

Model: a node is a (station, line) pair, so that changing line costs time.

| file                      | grain                                     | content                                  |
|---------------------------|-------------------------------------------|------------------------------------------|
| metro_edges.parquet       | directed edge between two nodes           | ride (median minutes) or transfer (walk) |
| metro_headways.parquet    | day type x line x station x direction x h | departures in that service hour          |
| metro_service_days.json   | -                                         | reference day of each day type           |
| metro_lines.parquet       | metro line                                | GTFS colours (route_color, text colour)  |
| metro_platforms.parquet   | GTFS platform (stop_id)                   | station and line: all serving needs from |
|                           |                                           | the 10 MB stop-times table               |

Inputs: `metro_stop_times.parquet` and `stations.parquet` from `make data`, plus `calendar.txt`,
`calendar_dates.txt` and `transfers.txt` read from the GTFS archive.

Times past midnight are GTFS service times ("25:10:00" is 01:10 the next morning, still on
the previous day's service), so hours run from 0 to 27 here.
"""

import argparse
import json
import logging
import sys
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import holidays
import networkx as nx
import pandas as pd

from metro_malin.config import PROCESSED_DIR, RAW_DIR
from metro_malin.data.gtfs import line_sort_key
from metro_malin.logging_setup import setup_logging

logger = logging.getLogger(__name__)

DAY_TYPES = ("weekday", "saturday", "sunday")
_WEEKDAY_COLUMNS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
# Used only where the GTFS gives no transfer between two lines of a station (reported).
DEFAULT_TRANSFER_MIN = 4.0
# A ride edge seen on fewer trips over the three reference days is a one-off (a trip skipping
# stations, a GTFS glitch): routing on it would invent a fast non-stop link. Dropped, reported.
MIN_RIDE_TRIPS = 5
GTFS_ZIP = RAW_DIR / "gtfs" / "IDFM-gtfs.zip"


class GraphBuildError(RuntimeError):
    """A check on the network failed: routing on it would give wrong answers."""


def day_type(day: date) -> str:
    """IDFM-style day type: public holidays run the Sunday service."""
    if day.weekday() == 6 or day in holidays.France(years=day.year):
        return "sunday"
    return "saturday" if day.weekday() == 5 else "weekday"


def to_seconds(hms: pd.Series) -> pd.Series:
    """GTFS "HH:MM:SS" (HH may exceed 23) to seconds since the start of the service day."""
    parts = hms.str.split(":", expand=True).astype(int)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def active_services(calendar: pd.DataFrame, calendar_dates: pd.DataFrame, day: date) -> set[str]:
    """Service ids running on `day`: weekly pattern within its validity, then the exceptions."""
    stamp = day.strftime("%Y%m%d")
    weekly = calendar[
        (calendar[_WEEKDAY_COLUMNS[day.weekday()]] == "1")
        & (calendar["start_date"] <= stamp)
        & (calendar["end_date"] >= stamp)
    ]
    exceptions = calendar_dates[calendar_dates["date"] == stamp]
    services = set(weekly["service_id"]) | set(exceptions.loc[exceptions["exception_type"] == "1", "service_id"])
    return services - set(exceptions.loc[exceptions["exception_type"] == "2", "service_id"])


def reference_days(calendar: pd.DataFrame, calendar_dates: pd.DataFrame, trips_per_service: pd.Series) -> dict:
    """For each day type, the feed day with the median number of metro trips.

    The median avoids both a day cut short by works and an unusual reinforced day.
    """
    starts = pd.concat([calendar["start_date"], calendar_dates["date"]])
    ends = pd.concat([calendar["end_date"], calendar_dates["date"]])
    first, last = (datetime.strptime(value, "%Y%m%d").date() for value in (starts.min(), ends.max()))
    counts: dict[str, list[tuple[int, date]]] = {name: [] for name in DAY_TYPES}
    day = first
    while day <= last:
        services = active_services(calendar, calendar_dates, day)
        n_trips = int(trips_per_service[trips_per_service.index.isin(services)].sum())
        if n_trips:
            counts[day_type(day)].append((n_trips, day))
        day += timedelta(days=1)
    missing = [name for name, days in counts.items() if not days]
    if missing:
        raise GraphBuildError(f"the GTFS feed has no metro service on any {', '.join(missing)}")
    return {name: sorted(days)[(len(days) - 1) // 2][1] for name, days in counts.items()}


def legs(stop_times: pd.DataFrame) -> pd.DataFrame:
    """Consecutive stops of each trip: one row per departure that has a next stop."""
    df = stop_times.sort_values(["trip_id", "stop_sequence"])
    departure = to_seconds(df["departure_time"])
    following = df.groupby("trip_id")[["zdc_id", "departure_time"]].shift(-1)
    out = pd.DataFrame(
        {
            "line": df["line"],
            "direction_id": df["direction_id"],
            "from_zdc": df["zdc_id"],
            "to_zdc": following["zdc_id"],
            "departure_s": departure,
            "minutes": (to_seconds(following["departure_time"].fillna("00:00:00")) - departure) / 60,
        }
    )
    out = out[out["to_zdc"].notna()].astype({"to_zdc": "int64"})
    return out[out["from_zdc"] != out["to_zdc"]]


def ride_edges(all_legs: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Median running time between consecutive stations of a line, departure to departure (dwell
    included). Returns (kept edges, edges dropped for having fewer than `MIN_RIDE_TRIPS` trips)."""
    edges = (
        all_legs.groupby(["line", "from_zdc", "to_zdc"])["minutes"]
        .agg(minutes="median", trips="size")
        .reset_index()
    )
    edges = edges.assign(kind="ride", from_line=edges["line"], to_line=edges["line"], source="gtfs")
    rare = edges["trips"] < MIN_RIDE_TRIPS
    return edges[~rare], edges[rare]


def headways(legs_by_day_type: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Departures per day type, line, station, direction and service hour."""
    frames = []
    for name, day_legs in legs_by_day_type.items():
        counts = (
            day_legs.assign(hour=day_legs["departure_s"] // 3600)
            .groupby(["line", "from_zdc", "direction_id", "hour"])
            .size()
            .rename("departures")
            .reset_index()
            .rename(columns={"from_zdc": "zdc_id"})
        )
        frames.append(counts.assign(day_type=name))
    return pd.concat(frames, ignore_index=True)[["day_type", "line", "zdc_id", "direction_id", "hour", "departures"]]


_TRANSFER_COLUMNS = {"zdc_id_from": "from_zdc", "line_from": "from_line", "zdc_id_to": "to_zdc", "line_to": "to_line"}


def transfer_edges(transfers: pd.DataFrame, platforms: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    """Walking transfers between nodes, from GTFS platform-to-platform times.

    `platforms` maps each metro platform (stop_id) to its station and line. A station whose
    lines have no GTFS transfer between them gets `DEFAULT_TRANSFER_MIN`; those pairs are
    returned for the report.
    """
    side = platforms.set_index("stop_id")[["zdc_id", "line"]]
    pairs = transfers.join(side.add_suffix("_from"), on="from_stop_id").join(side.add_suffix("_to"), on="to_stop_id")
    pairs = pairs.dropna(subset=["zdc_id_from", "zdc_id_to"])
    pairs = pairs[(pairs["zdc_id_from"] != pairs["zdc_id_to"]) | (pairs["line_from"] != pairs["line_to"])]
    edges = (
        pairs.assign(minutes=pairs["min_transfer_time"].astype(float) / 60)
        .groupby(["zdc_id_from", "line_from", "zdc_id_to", "line_to"])["minutes"]
        .median()
        .reset_index()
        .rename(columns=_TRANSFER_COLUMNS)
        .astype({"from_zdc": "int64", "to_zdc": "int64"})
        .assign(source="gtfs")
    )

    known = set(zip(edges["from_zdc"], edges["from_line"], edges["to_zdc"], edges["to_line"]))
    filled = [
        {"from_zdc": zdc, "from_line": a, "to_zdc": zdc, "to_line": b,
         "minutes": DEFAULT_TRANSFER_MIN, "source": "default"}
        for zdc, lines in platforms.groupby("zdc_id")["line"]
        for a in sorted(set(lines))
        for b in sorted(set(lines))
        if a != b and (zdc, a, zdc, b) not in known
    ]
    edges = pd.concat([edges, pd.DataFrame(filled, columns=edges.columns)], ignore_index=True)
    return edges.assign(kind="transfer", line=None, trips=0), filled


EDGE_COLUMNS = ["kind", "from_zdc", "from_line", "to_zdc", "to_line", "line", "minutes", "trips", "source"]


def build_tables(
    stop_times: pd.DataFrame, calendar: pd.DataFrame, calendar_dates: pd.DataFrame, transfers: pd.DataFrame
) -> tuple[pd.DataFrame, pd.DataFrame, dict, dict]:
    """Return (edges, headways, reference days, report)."""
    trips_per_service = stop_times.drop_duplicates("trip_id").groupby("service_id").size()
    days = reference_days(calendar, calendar_dates, trips_per_service)
    legs_by_day_type = {
        name: legs(stop_times[stop_times["service_id"].isin(active_services(calendar, calendar_dates, day))])
        for name, day in days.items()
    }
    rides, rare = ride_edges(pd.concat(legs_by_day_type.values(), ignore_index=True))
    platforms = stop_times.drop_duplicates("stop_id")[["stop_id", "zdc_id", "line"]]
    walks, defaults = transfer_edges(transfers, platforms)
    edges = pd.concat([rides[EDGE_COLUMNS], walks[EDGE_COLUMNS]], ignore_index=True)
    transfers_only = edges[edges["kind"] == "transfer"]
    report = {
        "reference_days": {name: day.isoformat() for name, day in days.items()},
        "ride_edges": int((edges["kind"] == "ride").sum()),
        "rare_ride_edges_dropped": rare[["line", "from_zdc", "to_zdc", "trips"]].to_dict("records"),
        "transfer_edges": len(transfers_only),
        "transfers_between_stations": int((transfers_only["from_zdc"] != transfers_only["to_zdc"]).sum()),
        "default_transfers": defaults,
    }
    return edges, headways(legs_by_day_type), {name: day.isoformat() for name, day in days.items()}, report


def to_graph(edges: pd.DataFrame, stations: pd.DataFrame | None = None) -> nx.DiGraph:
    """Directed graph whose nodes are (zdc_id, line) tuples.

    A directed graph holds one edge per pair of nodes. The GTFS also lists street walks between
    neighbouring stations of the same line (Cité - Saint-Michel on line 4): such a walk joins
    the same two nodes as the train ride and must not replace it, so rides are added first and
    a walk is kept only where no ride exists. `graph.graph["walks_shadowed_by_rides"]` counts
    the walks set aside.
    """
    graph = nx.DiGraph(walks_shadowed_by_rides=0)
    names = stations.set_index("zdc_id")["name"].to_dict() if stations is not None else {}
    ordered = edges.assign(_order=(edges["kind"] != "ride").astype(int)).sort_values("_order", kind="stable")
    for row in ordered.itertuples(index=False):
        u, v = (row.from_zdc, row.from_line), (row.to_zdc, row.to_line)
        for zdc, line in (u, v):
            if (zdc, line) not in graph:
                graph.add_node((zdc, line), zdc_id=zdc, line=line, name=names.get(zdc, str(zdc)))
        if graph.has_edge(u, v):
            graph.graph["walks_shadowed_by_rides"] += 1
            continue
        graph.add_edge(u, v, kind=row.kind, minutes=row.minutes)
    return graph


def check(graph: nx.DiGraph, stations: pd.DataFrame) -> dict:
    """Every station is in the graph, each line's rides form one connected line, and every
    node can reach every other one."""
    in_graph = {zdc for zdc, _ in graph.nodes}
    missing = sorted(set(stations["zdc_id"]) - in_graph)
    if missing:
        raise GraphBuildError(f"{len(missing)} stations missing from the graph: {missing[:5]}")
    for line in sorted({line for _, line in graph.nodes}):
        rides = nx.Graph([(u, v) for u, v, d in graph.edges(data=True) if d.get("kind") == "ride" and u[1] == line])
        if rides.number_of_nodes() and not nx.is_connected(rides):
            parts = nx.number_connected_components(rides)
            raise GraphBuildError(f"line {line}: its rides form {parts} separate pieces")
    components = list(nx.strongly_connected_components(graph))
    if len(components) > 1:
        smallest = sorted(min(components, key=len))
        raise GraphBuildError(f"the network is split into {len(components)} parts, e.g. {smallest[:5]}")
    return {"nodes": graph.number_of_nodes(), "stations": len(in_graph), "lines_connected": True,
            "strongly_connected": True, "walks_shadowed_by_rides": graph.graph.get("walks_shadowed_by_rides", 0)}


def metro_lines(routes: pd.DataFrame) -> pd.DataFrame:
    """One row per metro line with its GTFS colours, as "#RRGGBB"."""
    metro = routes[routes["route_type"] == "1"].drop_duplicates("route_short_name")
    return pd.DataFrame({
        "line": metro["route_short_name"],
        "color": "#" + metro["route_color"].str.upper(),
        "text_color": "#" + metro["route_text_color"].str.upper(),
    }).sort_values("line", key=lambda s: s.map(line_sort_key)).reset_index(drop=True)


def _read_gtfs(gtfs_zip: Path, name: str) -> pd.DataFrame:
    with zipfile.ZipFile(gtfs_zip) as zf, zf.open(name) as fh:
        return pd.read_csv(fh, dtype=str, keep_default_na=False)


def build(processed_dir: Path = PROCESSED_DIR, gtfs_zip: Path = GTFS_ZIP) -> dict:
    stop_times = pd.read_parquet(processed_dir / "metro_stop_times.parquet")
    stations = pd.read_parquet(processed_dir / "stations.parquet")
    edges, hw, days, report = build_tables(
        stop_times,
        _read_gtfs(gtfs_zip, "calendar.txt"),
        _read_gtfs(gtfs_zip, "calendar_dates.txt"),
        _read_gtfs(gtfs_zip, "transfers.txt"),
    )
    report.update(check(to_graph(edges), stations))
    metro_lines(_read_gtfs(gtfs_zip, "routes.txt")).to_parquet(processed_dir / "metro_lines.parquet", index=False)
    platforms = stop_times.drop_duplicates("stop_id")[["stop_id", "zdc_id", "line"]]
    platforms.to_parquet(processed_dir / "metro_platforms.parquet", index=False)
    edges.to_parquet(processed_dir / "metro_edges.parquet", index=False)
    hw.to_parquet(processed_dir / "metro_headways.parquet", index=False)
    (processed_dir / "metro_service_days.json").write_text(json.dumps(days, indent=1), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args()
    setup_logging()
    try:
        report = build()
    except (GraphBuildError, FileNotFoundError) as exc:
        logger.error(f"Metro graph build failed: {exc}")
        return 1
    logger.info("Metro graph built", extra={"extra": report})
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Metro stations and stop times from the IDFM GTFS feed.

GTFS structure used here: `routes` (route_type 1 = metro) -> `trips` -> `stop_times` ->
`stops`. A metro platform (`stop_id`) belongs to a station through `parent_station`,
written `IDFM:<zdc_id>`, which is the same id as the station id of the validation files.
`stop_times.txt` is about 1 GB, so it is streamed and filtered on metro trips.
"""

import re
import zipfile
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv

METRO_ROUTE_TYPE = "1"
STOP_TIME_COLUMNS = ["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence"]
_ZDC = re.compile(r"^IDFM:(\d+)$")


def _read_small(zf: zipfile.ZipFile, name: str, columns: list[str] | None = None) -> pd.DataFrame:
    with zf.open(name) as fh:
        return pd.read_csv(fh, dtype=str, usecols=columns, keep_default_na=False)


def line_sort_key(name: str) -> tuple[int, str]:
    """Natural order for line names: 1, 2, 3, 3B, ..., 7B, ..., 14."""
    match = re.match(r"(\d+)(.*)", name)
    return (int(match[1]), match[2]) if match else (999, name)


def metro_routes(zf: zipfile.ZipFile) -> pd.DataFrame:
    routes = _read_small(zf, "routes.txt", ["route_id", "route_short_name", "route_type"])
    return routes[routes["route_type"] == METRO_ROUTE_TYPE][["route_id", "route_short_name"]]


def metro_trips(zf: zipfile.ZipFile, routes: pd.DataFrame) -> pd.DataFrame:
    trips = _read_small(zf, "trips.txt", ["route_id", "service_id", "trip_id", "direction_id"])
    return trips[trips["route_id"].isin(routes["route_id"])]


def metro_stop_times(zf: zipfile.ZipFile, trip_ids: pd.Series, block_size: int = 1 << 24) -> pd.DataFrame:
    """Stream `stop_times.txt` and keep only rows of the given trips."""
    wanted = pa.array(trip_ids.unique(), type=pa.string())
    convert = pacsv.ConvertOptions(
        include_columns=STOP_TIME_COLUMNS, column_types={c: pa.string() for c in STOP_TIME_COLUMNS}
    )
    batches = []
    with zf.open("stop_times.txt") as fh:
        reader = pacsv.open_csv(fh, read_options=pacsv.ReadOptions(block_size=block_size), convert_options=convert)
        for batch in reader:
            mask = pc.is_in(batch.column("trip_id"), value_set=wanted)
            if pc.any(mask).as_py():
                batches.append(batch.filter(mask))
    empty = pa.table({c: pa.array([], pa.string()) for c in STOP_TIME_COLUMNS})
    frame = (pa.Table.from_batches(batches) if batches else empty).to_pandas()
    frame["stop_sequence"] = frame["stop_sequence"].astype(int)
    return frame


def build_metro_tables(gtfs_zip: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (stations, stop_times) for the metro network.

    stations: one row per station (zdc_id, name, lat, lon, lines, n_lines).
    stop_times: metro stop times enriched with route, line name and zdc_id, for routing.
    """
    with zipfile.ZipFile(gtfs_zip) as zf:
        routes = metro_routes(zf)
        trips = metro_trips(zf, routes)
        stop_times = metro_stop_times(zf, trips["trip_id"])
        stops = _read_small(zf, "stops.txt", ["stop_id", "stop_name", "stop_lat", "stop_lon", "parent_station"])

    platforms = stops[stops["stop_id"].isin(stop_times["stop_id"].unique())][["stop_id", "parent_station"]]
    platforms = platforms.assign(zdc_id=platforms["parent_station"].str.extract(_ZDC, expand=False))
    if platforms["zdc_id"].isna().any():
        orphans = platforms.loc[platforms["zdc_id"].isna(), "stop_id"].tolist()[:5]
        raise ValueError(f"metro platforms without an IDFM parent station: {orphans}")

    enriched = (
        stop_times.merge(trips, on="trip_id")
        .merge(routes, on="route_id")
        .merge(platforms[["stop_id", "zdc_id"]], on="stop_id")
        .astype({"zdc_id": "int64"})
        .rename(columns={"route_short_name": "line"})
    )

    lines = (
        enriched.groupby("zdc_id")["line"]
        .agg(lambda s: sorted(set(s), key=line_sort_key))
        .rename("lines")
        .reset_index()
    )
    parents = stops[stops["stop_id"].str.fullmatch(r"IDFM:\d+")].assign(
        zdc_id=lambda d: d["stop_id"].str.extract(_ZDC, expand=False).astype("int64")
    )
    stations = (
        lines.merge(parents[["zdc_id", "stop_name", "stop_lat", "stop_lon"]], on="zdc_id", how="left")
        .rename(columns={"stop_name": "name", "stop_lat": "lat", "stop_lon": "lon"})
        .astype({"lat": float, "lon": float})
    )
    stations["n_lines"] = stations["lines"].str.len()
    stations["lines"] = stations["lines"].str.join("|")
    return stations[["zdc_id", "name", "lat", "lon", "lines", "n_lines"]], enriched

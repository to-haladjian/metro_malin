"""Place collected PRIM disruptions on the metro graph from their structured fields.

A PRIM disruption lists, for each impacted line, the platforms (`stop_point`) it concerns,
both directions included, and a short label ("Trafic interrompu", "Train stationne"...). That
is enough to build a `LineDisruption` without reading the free text:

- no platform listed: the whole line;
- one station: that station;
- several stations: the segment between the two that are furthest apart along the line.

This structured placement is the reference the message extractor is later compared with
(its downstream score: does the text lead to the same part of the graph?).
"""

import re
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations

import networkx as nx
import pandas as pd

from metro_malin.collect.prim import parse_datetime
from metro_malin.graph.disruptions import DisruptionMappingError, LineDisruption, _line_graph

# PRIM short label -> effect on the graph; the first match wins ("Reprise progressive / trafic
# reste perturbé" is a disruption that is easing, still a disruption).
_EFFECTS = [
    ("interrupted", re.compile(r"interromp", re.IGNORECASE)),
    ("not_served", re.compile(r"desservi|fermée", re.IGNORECASE)),
    ("train_held", re.compile(r"stationn", re.IGNORECASE)),
    ("slowed", re.compile(r"vitesse|ralenti", re.IGNORECASE)),
    ("disrupted", re.compile(r"perturb|reprise", re.IGNORECASE)),
]


def effect_of(short_message: str | None, title: str | None = None) -> str | None:
    """Graph effect from the short label (else the title); None when it has no effect on service."""
    text = f"{short_message or ''} {title or ''}"
    return next((effect for effect, pattern in _EFFECTS if pattern.search(text)), None)


def platform_index(stop_times: pd.DataFrame) -> dict[str, tuple[int, str]]:
    """GTFS platform id ("IDFM:463186") -> (station zdc_id, line)."""
    platforms = stop_times.drop_duplicates("stop_id")
    rows = zip(platforms["stop_id"], platforms["zdc_id"], platforms["line"])
    return {stop: (int(zdc), line) for stop, zdc, line in rows}


@dataclass(frozen=True)
class PlacedDisruption:
    id: str
    line: str
    effect: str
    stations: tuple[int, ...]
    disruption: LineDisruption
    moment: datetime  # when it is replayed: first seen, or the start of its period if later
    cause: str | None
    message: str | None
    placed_by: str = "prim"  # "prim" (structured fields), or the text extraction: "llm" or "rules"


def _segment_ends(graph: nx.DiGraph, line: str, stations: set[int]) -> tuple[int, int]:
    """The two listed stations furthest apart along the line."""
    line_graph = _line_graph(graph, line)
    nodes = [(zdc, line) for zdc in sorted(stations) if (zdc, line) in line_graph]
    if len(nodes) < 2:
        raise DisruptionMappingError(f"line {line}: fewer than two listed stations are on the line")
    lengths = {(a, b): nx.shortest_path_length(line_graph, a, b) for a, b in combinations(nodes, 2)}
    a, b = max(lengths, key=lambda pair: (lengths[pair], pair))
    return a[0], b[0]


def replay_moment(first_seen: datetime, periods: list[dict]) -> datetime:
    """Planned works are announced days ahead: replay them when they start, not when announced."""
    begins = [parse_datetime(p.get("begin")) for p in periods or []]
    begins = [b for b in begins if b is not None]
    start = min(begins) if begins else None
    return start if start is not None and start > first_seen else first_seen


def place(record: dict, platforms: dict[str, tuple[int, str]], graph: nx.DiGraph) -> list[PlacedDisruption]:
    """One placed disruption per impacted metro line. Raises DisruptionMappingError when the
    record cannot be placed (no effect on service, line or stations unknown to the graph)."""
    effect = effect_of(record.get("short_message"), record.get("title"))
    if effect is None:
        raise DisruptionMappingError("no effect on service in the short label")
    moment = replay_moment(record["first_seen_at"], record.get("application_periods") or [])
    placed = []
    for line_info in record.get("impacted_lines") or []:
        if line_info.get("mode") != "Metro":
            continue
        line = line_info.get("short_name") or line_info.get("name")
        stations = {
            platforms[obj["id"].removeprefix("stop_point:")][0]
            for obj in line_info.get("objects") or []
            if obj.get("type") == "stop_point"
            and platforms.get(obj["id"].removeprefix("stop_point:"), (None, None))[1] == line
        }
        if not stations:
            disruption = LineDisruption(line, effect)
        elif len(stations) == 1:
            disruption = LineDisruption(line, effect, station_zdc=next(iter(stations)))
        else:
            start, end = _segment_ends(graph, line, stations)
            disruption = LineDisruption(line, effect, from_zdc=start, to_zdc=end)
        _line_graph(graph, line)  # unknown line -> DisruptionMappingError
        placed.append(PlacedDisruption(record["id"], line, effect, tuple(sorted(stations)), disruption, moment,
                                       record.get("cause"), record.get("message")))
    if not placed:
        raise DisruptionMappingError("no metro line in the record")
    return placed

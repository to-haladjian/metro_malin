"""Place collected disruptions on the metro graph from the text of their message.

PRIM's structured fields give the line and a list of platforms, but not what each listed station
is: a bound of the cut section, a closed station, or only where the incident happened. They also
give a single effect. The text says it: "Trafic interrompu entre Pte de Vanves et Châtillon et
perturbé sur le reste de la ligne en raison d'un bagage oublié à Châtillon" is an interrupted
section plus a disrupted rest of the line, and Châtillon as the incident place adds nothing.

The extraction (`nlp`: the LLM's, stored at collection time, else the rules) gives segments,
assembled into impacts by the annotation guide's rules (`nlp.assemble`). Each station name is
then linked to a GTFS station of the disrupted line (`linking`):

- an impact is kept when all its names link confidently to stations of the line and the section
  exists on the graph; otherwise it is left out;
- effects with no consequence on the metro graph (a diverted bus, a closed access while trains
  still stop) are left out;
- the direction is not used: a one-way disruption blocks both directions, which is prudent;
- a message about several metro lines: each impact is placed on every line serving its stations.

When the text gives no impact that can be placed, the caller falls back to the structured
placement (`prim_disruptions.place`), so using the text never loses a disruption.
"""

import networkx as nx
import pandas as pd

from metro_malin.graph.disruptions import EFFECT_FACTORS, DisruptionMappingError, LineDisruption, affected_part
from metro_malin.graph.prim_disruptions import PlacedDisruption, replay_moment
from metro_malin.linking import StationLinker
from metro_malin.nlp.assemble import Impact, impacts
from metro_malin.nlp.schema import Annotation

GRAPH_EFFECTS = frozenset(EFFECT_FACTORS) | {"interrupted", "not_served"}


class LineLinkers:
    """Station-name linking restricted to the stations of one line ("Châtillon" on line 13 is
    Châtillon - Montrouge), one linker per line, built on first use."""

    def __init__(self, stations: pd.DataFrame):
        """`stations`: columns zdc_id, name, lines ("1|4|7")."""
        self._stations = stations
        self._linkers: dict[str, StationLinker] = {}

    def zdc(self, name: str | None, line: str) -> int | None:
        """The station of `line` that `name` designates, or None when the match is not confident."""
        if not name:
            return None
        if line not in self._linkers:
            on_line = self._stations["lines"].astype(str).str.split("|").map(lambda lines: line in lines)
            self._linkers[line] = StationLinker(self._stations[on_line])
        best = self._linkers[line].link(name).best
        return best.zdc_id if best else None


def metro_lines(record: dict) -> list[str]:
    lines = [info.get("short_name") or info.get("name") for info in record.get("impacted_lines") or []
             if info.get("mode") == "Metro"]
    return list(dict.fromkeys(line for line in lines if line))


def _disruption(impact: Impact, line: str, linkers: LineLinkers) -> LineDisruption | None:
    if impact.scope == "whole_line":
        return LineDisruption(line, impact.effect)
    if impact.scope == "station":
        station = linkers.zdc(impact.station, line)
        return LineDisruption(line, impact.effect, station_zdc=station) if station is not None else None
    start, end = linkers.zdc(impact.start, line), linkers.zdc(impact.end, line)
    if start is None or end is None or start == end:
        return None
    return LineDisruption(line, impact.effect, from_zdc=start, to_zdc=end)


def place_from_text(record: dict, annotation: Annotation, linkers: LineLinkers, graph: nx.DiGraph,
                    placed_by: str) -> list[PlacedDisruption]:
    """The record's impacts read from its text, placed on the graph. Raises DisruptionMappingError
    when none can be placed (the caller then uses the structured fields)."""
    lines = metro_lines(record)
    if not lines:
        raise DisruptionMappingError("no metro line in the record")
    moment = replay_moment(record["first_seen_at"], record.get("application_periods") or [])
    placed: dict[LineDisruption, PlacedDisruption] = {}
    for impact in impacts(annotation):
        if impact.effect not in GRAPH_EFFECTS:
            continue
        for line in lines:
            disruption = _disruption(impact, line, linkers)
            if disruption is None or disruption in placed:
                continue
            try:
                affected_part(graph, disruption)
            except DisruptionMappingError:
                continue
            stations = tuple(sorted(z for z in (disruption.from_zdc, disruption.to_zdc, disruption.station_zdc)
                                    if z is not None))
            placed[disruption] = PlacedDisruption(record["id"], line, impact.effect, stations, disruption, moment,
                                                  record.get("cause"), record.get("message"), placed_by)
    if not placed:
        raise DisruptionMappingError("the text gives no impact that can be placed on the graph")
    return list(placed.values())

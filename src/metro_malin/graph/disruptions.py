"""Turn line disruptions into changes on the metro graph.

A disruption names a line and where it applies: the whole line, a segment between two
stations, or one station (station ids are GTFS `zdc_id`, as resolved by the message
extractor). Its effect decides what routing does:

| effect            | on the affected part of the line                                     |
|-------------------|----------------------------------------------------------------------|
| interrupted       | ride edges removed, both directions                                  |
| not_served        | trains pass but do not stop: no boarding, alighting or transfer there |
| slowed            | ride time x 1.5                                                       |
| disrupted         | ride time x 1.3, waiting time x 2                                     |
| train_held        | ride time x 1.3, waiting time x 2                                     |
| reduced_service   | waiting time x 2                                                      |

The factors are planning assumptions, not measurements. They are to be calibrated once the
collected history links messages to observed delays; until then, the explanation given to
the traveller must present them as estimates.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

import networkx as nx

Effect = Literal["interrupted", "not_served", "slowed", "disrupted", "train_held", "reduced_service"]
Node = tuple[int, str]
Edge = tuple[Node, Node]

# effect -> (ride time factor, waiting time factor)
EFFECT_FACTORS: dict[str, tuple[float, float]] = {
    "slowed": (1.5, 1.0),
    "disrupted": (1.3, 2.0),
    "train_held": (1.3, 2.0),
    "reduced_service": (1.0, 2.0),
}


class DisruptionMappingError(ValueError):
    """The disruption cannot be placed on the graph (unknown line, station not on the line...)."""


@dataclass(frozen=True)
class LineDisruption:
    line: str
    effect: Effect
    from_zdc: int | None = None
    to_zdc: int | None = None
    station_zdc: int | None = None

    @property
    def scope(self) -> str:
        if self.from_zdc is not None and self.to_zdc is not None:
            return "segment"
        if self.station_zdc is not None:
            return "station"
        if self.from_zdc is None and self.to_zdc is None:
            return "whole_line"
        raise DisruptionMappingError(f"line {self.line}: a segment needs both ends")


@dataclass
class GraphChanges:
    """What routing must apply on top of the base graph."""

    blocked: set[Edge] = field(default_factory=set)
    closed: set[Node] = field(default_factory=set)
    ride_factor: dict[Edge, float] = field(default_factory=dict)
    wait_factor: dict[Node, float] = field(default_factory=dict)

    def merge(self, other: "GraphChanges") -> None:
        """Several disruptions on the same place: the strongest factor wins."""
        self.blocked |= other.blocked
        self.closed |= other.closed
        for edge, factor in other.ride_factor.items():
            self.ride_factor[edge] = max(factor, self.ride_factor.get(edge, 1.0))
        for node, factor in other.wait_factor.items():
            self.wait_factor[node] = max(factor, self.wait_factor.get(node, 1.0))


def _line_graph(graph: nx.DiGraph, line: str) -> nx.Graph:
    """The line's ride edges, undirected (a segment "between X and Y" covers both directions)."""
    edges = [(u, v) for u, v, d in graph.edges(data=True) if d["kind"] == "ride" and u[1] == line]
    if not edges:
        raise DisruptionMappingError(f"unknown metro line: {line}")
    return nx.Graph(edges)


def affected_part(graph: nx.DiGraph, disruption: LineDisruption) -> tuple[set[Node], set[Edge]]:
    """Nodes and directed ride edges of the line covered by the disruption."""
    line_graph = _line_graph(graph, disruption.line)
    line = disruption.line
    scope = disruption.scope
    if scope == "whole_line":
        nodes = set(line_graph.nodes)
    elif scope == "station":
        nodes = {(disruption.station_zdc, line)}
    else:
        ends = [(disruption.from_zdc, line), (disruption.to_zdc, line)]
        try:
            nodes = set(nx.shortest_path(line_graph, *ends))
        except (nx.NodeNotFound, nx.NetworkXNoPath) as exc:
            raise DisruptionMappingError(f"line {line}: no segment between {ends[0][0]} and {ends[1][0]}") from exc
    unknown = [node for node in nodes if node not in line_graph]
    if unknown:
        raise DisruptionMappingError(f"line {line} does not serve station {unknown[0][0]}")

    if scope == "station":
        edges = {(u, v) for u, v in graph.edges(nodes) if graph.edges[u, v]["kind"] == "ride"}
        edges |= {(u, v) for u, v in graph.in_edges(nodes) if graph.edges[u, v]["kind"] == "ride"}
    else:
        edges = {(u, v) for u, v in graph.edges(nodes) if v in nodes and graph.edges[u, v]["kind"] == "ride"}
    return nodes, edges


def changes_for(graph: nx.DiGraph, disruptions: Iterable[LineDisruption]) -> GraphChanges:
    total = GraphChanges()
    for disruption in disruptions:
        nodes, edges = affected_part(graph, disruption)
        change = GraphChanges()
        if disruption.effect == "interrupted":
            change.blocked = edges
        elif disruption.effect == "not_served":
            change.closed = nodes
        else:
            ride, wait = EFFECT_FACTORS[disruption.effect]
            change.ride_factor = {edge: ride for edge in edges}
            change.wait_factor = {node: wait for node in nodes}
        total.merge(change)
    return total

"""Crowding- and disruption-aware routes on the metro graph.

The cost of a route, in minutes, is

    ride time + waiting time + walking time + transfer penalty x transfers
    + crowd_aversion x crowd exposure

- Waiting time when boarding is half the interval between trains at that station, line and
  hour, on the day type of the departure (weekday, Saturday, Sunday/holiday).
- Crowd exposure is the time spent waiting or riding, weighted by a crowding index of the
  stations involved (0 = empty, 1 = the station's usual weekday peak). It comes from the
  forecast; without it, routing is on time only.
- `crowd_aversion` (λ) is the traveller's tolerance: 0 ignores crowding, 1 counts a minute in
  a peak-level crowd as two minutes.

Approximations: the whole journey uses the interval of the departure hour; a line's waiting
time is the median over its directions at that station.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import islice
from pathlib import Path
from zoneinfo import ZoneInfo

import networkx as nx
import pandas as pd

from metro_malin.config import PROCESSED_DIR
from metro_malin.graph.build import day_type, to_graph
from metro_malin.graph.disruptions import GraphChanges, LineDisruption, changes_for

PARIS = ZoneInfo("Europe/Paris")
ORIGIN, DESTINATION = ("origin", ""), ("destination", "")
SERVICE_DAY_START_HOUR = 4  # before 04:00, a trip belongs to the previous day's service
DEFAULT_TRANSFER_PENALTY_MIN = 2.0
MAX_CANDIDATES = 40  # simple paths examined to find k distinct alternatives
MAX_COST_RATIO = 1.5  # alternatives costing more than this x the best one are not proposed


class NoRouteError(LookupError):
    """No route at that time (service closed, stations cut off by disruptions...)."""


@dataclass(frozen=True)
class Leg:
    kind: str  # "ride" or "walk" (a transfer, within a station or between two stations)
    line: str | None
    from_zdc: int
    from_name: str
    to_zdc: int
    to_name: str
    minutes: float  # riding or walking
    wait_minutes: float = 0.0  # waiting before this ride
    stops: int = 0


@dataclass(frozen=True)
class Route:
    legs: tuple[Leg, ...]
    cost: float
    # Minutes riding or waiting, each weighted by the crowding index of the stations involved
    # (riding: mean of both ends; waiting: the boarding station). 0 without a crowding forecast.
    crowd_exposure: float = 0.0
    path: tuple[tuple[int, str], ...] = ()  # (station, line) nodes, in order

    @property
    def rides(self) -> list[Leg]:
        return [leg for leg in self.legs if leg.kind == "ride"]

    @property
    def lines(self) -> tuple[str, ...]:
        return tuple(leg.line for leg in self.rides)

    @property
    def transfers(self) -> int:
        return max(len(self.rides) - 1, 0)

    @property
    def ride_minutes(self) -> float:
        return sum(leg.minutes for leg in self.rides)

    @property
    def wait_minutes(self) -> float:
        return sum(leg.wait_minutes for leg in self.rides)

    @property
    def walk_minutes(self) -> float:
        return sum(leg.minutes for leg in self.legs if leg.kind == "walk")

    @property
    def total_minutes(self) -> float:
        return self.ride_minutes + self.wait_minutes + self.walk_minutes


def service_slot(when: datetime) -> tuple[date, str, int]:
    """(service day, day type, service hour 0-27) of a departure time, read in Paris time."""
    local = when.astimezone(PARIS) if when.tzinfo else when
    service_day = local.date() - timedelta(days=1) if local.hour < SERVICE_DAY_START_HOUR else local.date()
    hour = local.hour + 24 if local.hour < SERVICE_DAY_START_HOUR else local.hour
    return service_day, day_type(service_day), hour


def waiting_minutes(headways: pd.DataFrame, slot_day_type: str, hour: int) -> dict[tuple[int, str], float]:
    """Half the interval between trains, per (station, line), for one day type and hour.

    A station absent from the result has no departure in that hour: it cannot be boarded.
    """
    rows = headways[(headways["day_type"] == slot_day_type) & (headways["hour"] == hour)]
    halves = rows.assign(wait=30.0 / rows["departures"]).groupby(["zdc_id", "line"])["wait"].median()
    return {(int(zdc), line): float(wait) for (zdc, line), wait in halves.items()}


@dataclass
class Network:
    graph: nx.DiGraph
    headways: pd.DataFrame
    names: dict[int, str] = field(default_factory=dict)
    _waits: dict = field(default_factory=dict, repr=False)

    @classmethod
    def from_tables(cls, edges: pd.DataFrame, headways: pd.DataFrame, stations: pd.DataFrame) -> "Network":
        return cls(to_graph(edges, stations), headways, stations.set_index("zdc_id")["name"].to_dict())

    @classmethod
    def load(cls, processed_dir: Path = PROCESSED_DIR) -> "Network":
        return cls.from_tables(
            pd.read_parquet(processed_dir / "metro_edges.parquet"),
            pd.read_parquet(processed_dir / "metro_headways.parquet"),
            pd.read_parquet(processed_dir / "stations.parquet"),
        )

    def restricted(self, route: Route) -> "Network":
        """The network reduced to one route's edges: planning on it re-costs that route under
        other conditions (a disruption, another hour), or raises NoRouteError if it is cut."""
        edges = list(zip(route.path, route.path[1:]))
        return Network(self.graph.edge_subgraph(edges).copy(), self.headways, self.names, self._waits)

    def waits(self, slot_day_type: str, hour: int) -> dict[tuple[int, str], float]:
        key = (slot_day_type, hour)
        if key not in self._waits:
            self._waits[key] = waiting_minutes(self.headways, slot_day_type, hour)
        return self._waits[key]

    def lines_at(self, zdc_id: int) -> list[str]:
        return sorted(line for zdc, line in self.graph.nodes if zdc == zdc_id)

    def plan(
        self,
        origin: int,
        destination: int,
        depart_at: datetime,
        *,
        crowd_aversion: float = 0.0,
        crowding: Mapping[int, float] | None = None,
        disruptions: Iterable[LineDisruption] = (),
        transfer_penalty: float = DEFAULT_TRANSFER_PENALTY_MIN,
        k: int = 3,
        changes: GraphChanges | None = None,
    ) -> list[Route]:
        """Up to k routes with different line sequences, best first. Raises NoRouteError.

        `changes` (from `changes_for` on the full network) replaces `disruptions` when given:
        on a `restricted` network the disrupted part may not be placeable any more.
        """
        if origin == destination:
            raise ValueError("origin and destination are the same station")
        for zdc in (origin, destination):
            if not self.lines_at(zdc):
                raise ValueError(f"unknown metro station: {zdc}")

        _, slot_day_type, hour = service_slot(depart_at)
        waits = self.waits(slot_day_type, hour)
        changes = changes if changes is not None else changes_for(self.graph, disruptions)
        crowd = crowding or {}
        graph = self._with_ends(origin, destination)
        cost = _edge_cost(waits, changes, crowd, crowd_aversion, transfer_penalty)

        routes: list[Route] = []
        seen: set[tuple[str, ...]] = set()
        try:
            for path in islice(nx.shortest_simple_paths(graph, ORIGIN, DESTINATION, weight=cost), MAX_CANDIDATES):
                route = self._to_route(graph, path, cost, waits, changes, crowd)
                if routes and route.cost > routes[0].cost * MAX_COST_RATIO:
                    break
                if route.lines not in seen:
                    seen.add(route.lines)
                    routes.append(route)
                if len(routes) == k:
                    break
        except nx.NetworkXNoPath:
            pass
        if not routes:
            raise NoRouteError(f"no route from {origin} to {destination} at {depart_at:%H:%M}")
        return routes

    def _with_ends(self, origin: int, destination: int) -> nx.DiGraph:
        """The graph plus a virtual origin boarding every line of the origin station, and a
        virtual destination reached from every line of the destination station."""
        graph = self.graph.copy()
        for line in self.lines_at(origin):
            graph.add_edge(ORIGIN, (origin, line), kind="board", minutes=0.0)
        for line in self.lines_at(destination):
            graph.add_edge((destination, line), DESTINATION, kind="alight", minutes=0.0)
        return graph

    def _to_route(self, graph, path, cost, waits, changes, crowd) -> Route:
        legs: list[Leg] = []
        total, exposure = 0.0, 0.0
        pending_wait, boarding = 0.0, False
        for u, v in zip(path, path[1:]):
            data = graph.edges[u, v]
            total += cost(u, v, data)
            if data["kind"] in ("board", "transfer"):
                exposure += waits[v] * changes.wait_factor.get(v, 1.0) * crowd.get(v[0], 0.0)
            elif data["kind"] == "ride":
                level = (crowd.get(u[0], 0.0) + crowd.get(v[0], 0.0)) / 2
                exposure += data["minutes"] * changes.ride_factor.get((u, v), 1.0) * level
            if data["kind"] in ("board", "transfer"):
                pending_wait, boarding = waits[v] * changes.wait_factor.get(v, 1.0), True
                if data["kind"] == "transfer":
                    legs.append(self._leg("walk", None, u[0], v[0], data["minutes"]))
            elif data["kind"] == "ride":
                minutes = data["minutes"] * changes.ride_factor.get((u, v), 1.0)
                last = legs[-1] if legs else None
                if last and last.kind == "ride" and last.to_zdc == u[0] and not boarding:
                    legs[-1] = Leg(
                        "ride", last.line, last.from_zdc, last.from_name, v[0], self._name(v[0]),
                        last.minutes + minutes, last.wait_minutes, last.stops + 1,
                    )
                else:
                    legs.append(self._leg("ride", u[1], u[0], v[0], minutes, pending_wait, 1))
                pending_wait, boarding = 0.0, False
        nodes = tuple(node for node in path if node not in (ORIGIN, DESTINATION))
        return Route(tuple(legs), total, exposure, nodes)

    def _name(self, zdc: int) -> str:
        return self.names.get(zdc, str(zdc))

    def _leg(self, kind, line, from_zdc, to_zdc, minutes, wait=0.0, stops=0) -> Leg:
        return Leg(kind, line, from_zdc, self._name(from_zdc), to_zdc, self._name(to_zdc), minutes, wait, stops)


def _edge_cost(
    waits: Mapping[tuple[int, str], float],
    changes: GraphChanges,
    crowd: Mapping[int, float],
    crowd_aversion: float,
    transfer_penalty: float,
):
    """Edge weight for networkx; returning None hides the edge."""

    def cost(u, v, data) -> float | None:
        kind = data["kind"]
        if kind == "ride":
            if (u, v) in changes.blocked:
                return None
            minutes = data["minutes"] * changes.ride_factor.get((u, v), 1.0)
            level = (crowd.get(u[0], 0.0) + crowd.get(v[0], 0.0)) / 2
            return minutes * (1 + crowd_aversion * level)
        if kind == "alight":
            return None if u in changes.closed else 0.0
        # board or transfer: walk to the platform of v, then wait for a train of v's line
        if v in changes.closed or u in changes.closed or v not in waits:
            return None
        wait = waits[v] * changes.wait_factor.get(v, 1.0)
        penalty = transfer_penalty if kind == "transfer" else 0.0
        return data["minutes"] + penalty + wait * (1 + crowd_aversion * crowd.get(v[0], 0.0))

    return cost

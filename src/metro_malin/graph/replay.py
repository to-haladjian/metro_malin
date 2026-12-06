"""Replay collected disruptions to measure what the decision model changes: `python -m metro_malin.graph.replay`.

For each metro disruption collected from PRIM (placed on the graph from its structured fields),
trips whose usual route goes through the disrupted part are drawn, then planned several ways
at the moment the disruption was live, with the crowding forecast of that day and hour:

| strategy    | what it is                                                                  |
|-------------|-----------------------------------------------------------------------------|
| `ignore`    | the usual fastest route, taken anyway (a planner unaware of disruptions)    |
| `fastest`   | the fastest route given the disruption (crowding ignored)                    |
| `quiet_<λ>` | the route given the disruption and the crowds, for each crowd aversion λ     |

Reported overall and per effect, with 95% intervals by bootstrap over disruptions (the trips of
one disruption are not independent):
- `ignore`: share of usual routes that are cut, minutes lost when they are not;
- `quiet_<λ>` against `fastest`: share of trips rerouted, crowd exposure avoided, extra minutes.
  Sweeping λ draws the trade-off between time and crowding.

Limits: the crowding forecast does not know about the disruption itself (travellers moving
onto the alternative lines are not modelled, so the exposure avoided is an upper bound); the
graph is metro only, so a trip from or to a closed station, or beyond the cut on a one-line
branch, has no route at all here.
"""

import argparse
import json
import logging
import random
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from metro_malin.collect.store import Disruption
from metro_malin.config import PROCESSED_DIR, PROJECT_ROOT
from metro_malin.forecast.crowding import crowding_index
from metro_malin.graph.disruptions import DisruptionMappingError, GraphChanges, affected_part, changes_for
from metro_malin.graph.prim_disruptions import PlacedDisruption, place, platform_index
from metro_malin.graph.route import Network, NoRouteError, Route
from metro_malin.logging_setup import setup_logging
from metro_malin.tracking import flatten, log_file, log_metrics, log_params, tracked_run

logger = logging.getLogger(__name__)

CROWD_AVERSIONS = (0.5, 1.0, 2.0, 4.0)
TRIPS_PER_DISRUPTION = 5
MAX_ATTEMPTS = 80
ZONE_HOPS = 4  # trips are drawn among stations this many edges around the disrupted part
MAX_PER_EFFECT = 15
BOOTSTRAP_SAMPLES = 1000
REPORT_PATH = PROJECT_ROOT / "reports" / "route_replay.json"


def load_records(engine) -> list[dict]:
    """Collected disruptions that concern the metro."""
    with Session(engine) as session:
        rows = session.scalars(select(Disruption)).all()
    columns = ("id", "cause", "short_message", "title", "message", "impacted_lines", "application_periods",
               "first_seen_at")
    records = [{column: getattr(row, column) for column in columns} for row in rows]
    return [r for r in records if any(line.get("mode") == "Metro" for line in r["impacted_lines"] or [])]


def select_disruptions(records, platforms, network, horizon) -> tuple[list[PlacedDisruption], dict]:
    """Placeable disruptions within the forecast period, one per (line, effect, stations, hour),
    at most MAX_PER_EFFECT per effect (drawn at random, fixed seed)."""
    reasons: dict[str, int] = {}
    unique: dict[tuple, PlacedDisruption] = {}
    for record in records:
        try:
            placed = place(record, platforms, network.graph)
        except DisruptionMappingError as exc:
            reason = str(exc).split(":")[0]
            reasons[reason] = reasons.get(reason, 0) + 1
            continue
        for item in placed:
            local = pd.Timestamp(item.moment).tz_convert("Europe/Paris")
            if not horizon[0] <= local.tz_localize(None).normalize() <= horizon[1]:
                reasons["outside the forecast period"] = reasons.get("outside the forecast period", 0) + 1
                continue
            unique.setdefault((item.line, item.effect, item.stations, local.floor("h")), item)
    by_effect: dict[str, list[PlacedDisruption]] = {}
    for item in sorted(unique.values(), key=lambda d: (d.effect, d.id, d.line)):
        by_effect.setdefault(item.effect, []).append(item)
    rng = random.Random(13)
    chosen = [item for items in by_effect.values() for item in rng.sample(items, min(MAX_PER_EFFECT, len(items)))]
    seen = [r["first_seen_at"] for r in records if r.get("first_seen_at") is not None]
    selection = {
        "records": len(records),
        "collected_until": max(seen).isoformat() if seen else None,
        "placed_unique": len(unique),
        "not_placed": reasons,
        "available_per_effect": {effect: len(items) for effect, items in by_effect.items()},
        "replayed_per_effect": {effect: min(MAX_PER_EFFECT, len(items)) for effect, items in by_effect.items()},
    }
    return chosen, selection


def _zone(network: Network, nodes: set) -> list[int]:
    """Stations within ZONE_HOPS edges of the disrupted part."""
    undirected = network.graph.to_undirected(as_view=True)
    frontier, seen = set(nodes), set(nodes)
    for _ in range(ZONE_HOPS):
        frontier = {n for node in frontier for n in undirected.neighbors(node)} - seen
        seen |= frontier
    return sorted({zdc for zdc, _ in seen})


def touches(route: Route, changes: GraphChanges) -> bool:
    """Does the route ride a cut or slowed edge, wait at an affected platform, or board,
    alight or change at a station that is not served?"""
    edges = set(zip(route.path, route.path[1:]))
    if edges & (changes.blocked | set(changes.ride_factor)):
        return True
    changes_at = {node for u, v in edges if u[1] != v[1] for node in (u, v)}
    stops = {route.path[0], route.path[-1]} | changes_at
    return bool(stops & changes.closed) or bool(set(route.path) & set(changes.wait_factor))


def _row(route: Route | None, **context) -> dict:
    return {
        **context,
        "cut": route is None,
        "minutes": route.total_minutes if route else None,
        "exposure": route.crowd_exposure if route else None,
        "transfers": route.transfers if route else None,
        "lines": ">".join(route.lines) if route else None,
        "path": "|".join(f"{zdc}:{line}" for zdc, line in route.path) if route else None,
    }


def compare(network: Network, item: PlacedDisruption, changes: GraphChanges, crowd: dict, usual: Route) -> list[dict]:
    """One row per strategy for one trip."""
    origin, destination = usual.path[0][0], usual.path[-1][0]
    when = item.moment
    context = {
        "trip": f"{item.id}|{item.line}|{origin}-{destination}", "disruption": f"{item.id}|{item.line}",
        "line": item.line, "effect": item.effect, "moment": pd.Timestamp(when).isoformat(),
        "origin": origin, "destination": destination, "normal_minutes": usual.total_minutes,
    }

    def best(net: Network, aversion: float) -> Route | None:
        try:
            return net.plan(origin, destination, when, changes=changes, crowding=crowd, crowd_aversion=aversion, k=1)[0]
        except NoRouteError:
            return None

    rows = [_row(best(network.restricted(usual), 0.0), strategy="ignore", **context),
            _row(best(network, 0.0), strategy="fastest", **context)]
    rows += [_row(best(network, aversion), strategy=f"quiet_{aversion:g}", **context) for aversion in CROWD_AVERSIONS]
    return rows


def replay_one(network: Network, item: PlacedDisruption, crowd: dict, rng: random.Random) -> list[dict]:
    changes = changes_for(network.graph, [item.disruption])
    nodes, _ = affected_part(network.graph, item.disruption)
    zone = _zone(network, nodes)
    rows: list[dict] = []
    tried: set[tuple[int, int]] = set()
    found = 0
    for _ in range(MAX_ATTEMPTS):
        if found == TRIPS_PER_DISRUPTION or len(zone) < 2:
            break
        pair = tuple(rng.sample(zone, 2))
        if pair in tried:
            continue
        tried.add(pair)
        try:
            usual = network.plan(*pair, item.moment, k=1)[0]
        except NoRouteError:
            continue
        if touches(usual, changes):
            rows += compare(network, item, changes, crowd, usual)
            found += 1
    return rows


def replay(network: Network, placed: list[PlacedDisruption], forecast, profiles, peaks) -> pd.DataFrame:
    rng = random.Random(13)
    rows: list[dict] = []
    for item in placed:
        rows += replay_one(network, item, crowding_index(forecast, profiles, peaks, item.moment), rng)
    return pd.DataFrame(rows)


def summarize(rows: pd.DataFrame) -> dict:
    """Shares and gaps over the trips in `rows` (long format: one row per trip and strategy)."""
    wide = rows.pivot(index="trip", columns="strategy", values=["minutes", "exposure", "path", "cut"])
    fastest_ok = ~wide[("cut", "fastest")].astype(bool)
    ignore_kept = ~wide[("cut", "ignore")].astype(bool) & fastest_ok
    out = {
        "trips": len(wide),
        "disruptions": int(rows["disruption"].nunique()),
        "ignore_cut_share": float(wide[("cut", "ignore")].astype(bool).mean()),
        "ignore_minutes_lost_mean": float(
            (wide[("minutes", "ignore")] - wide[("minutes", "fastest")])[ignore_kept].mean()
        ) if ignore_kept.any() else None,
        "no_metro_route_share": float((~fastest_ok).mean()),
        "crowd_aversion": {},
    }
    ok = wide[fastest_ok]
    exposure = ok[("exposure", "fastest")].astype(float).sum()
    for aversion in CROWD_AVERSIONS:
        name = f"quiet_{aversion:g}"
        rerouted = ok[("path", name)] != ok[("path", "fastest")]
        extra = ok[("minutes", name)].astype(float) - ok[("minutes", "fastest")].astype(float)
        out["crowd_aversion"][f"{aversion:g}"] = {
            "rerouted_share": float(rerouted.mean()) if len(ok) else None,
            "exposure_avoided": float(1 - ok[("exposure", name)].astype(float).sum() / exposure) if exposure else None,
            "extra_minutes_mean": float(extra.mean()) if len(ok) else None,
            "extra_minutes_median_when_rerouted": float(extra[rerouted].median()) if rerouted.any() else None,
        }
    return out


def bootstrap(rows: pd.DataFrame, samples: int = BOOTSTRAP_SAMPLES, seed: int = 13) -> dict:
    """95% intervals of the main figures, resampling disruptions (clusters of trips)."""
    groups = [group for _, group in rows.groupby("disruption")]
    rng = np.random.default_rng(seed)
    draws: dict[str, list[float]] = {}
    for _ in range(samples):
        picked = rng.integers(0, len(groups), len(groups))
        sample = pd.concat([groups[i].assign(trip=groups[i]["trip"] + f"#{n}") for n, i in enumerate(picked)])
        summary = summarize(sample)
        values = {"ignore_cut_share": summary["ignore_cut_share"]}
        for aversion, figures in summary["crowd_aversion"].items():
            values[f"exposure_avoided_{aversion}"] = figures["exposure_avoided"]
            values[f"extra_minutes_mean_{aversion}"] = figures["extra_minutes_mean"]
        for key, value in values.items():
            if value is not None:
                draws.setdefault(key, []).append(value)
    return {key: [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))] for key, v in draws.items()}


def build_report(rows: pd.DataFrame, selection: dict) -> dict:
    return {
        "selection": selection,
        "overall": summarize(rows),
        "overall_ci95": bootstrap(rows),
        "by_effect": {effect: summarize(group) for effect, group in rows.groupby("effect")},
    }


def run(processed_dir: Path = PROCESSED_DIR, out: Path = REPORT_PATH) -> dict:
    from metro_malin.collect.store import make_engine
    from metro_malin.config import require_env

    network = Network.load(processed_dir)
    stop_times = pd.read_parquet(processed_dir / "metro_stop_times.parquet", columns=["stop_id", "zdc_id", "line"])
    forecast = pd.read_parquet(processed_dir / "forecast_daily.parquet")
    profiles = pd.read_parquet(processed_dir / "hourly_profiles.parquet")
    peaks = pd.read_parquet(processed_dir / "usual_peak.parquet").set_index("zdc_id")["peak_entries"]
    records = load_records(make_engine(require_env("DATABASE_URL")))
    horizon = (forecast["date"].min(), forecast["date"].max())
    placed, selection = select_disruptions(records, platform_index(stop_times), network, horizon)
    rows = replay(network, placed, forecast, profiles, peaks)
    rows.to_parquet(processed_dir / "route_replay_trips.parquet", index=False)
    result = build_report(rows, selection)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=REPORT_PATH)
    args = parser.parse_args()
    setup_logging()
    with tracked_run("route-replay", "collected disruptions"):
        log_params({"crowd_aversions": CROWD_AVERSIONS, "trips_per_disruption": TRIPS_PER_DISRUPTION,
                    "max_per_effect": MAX_PER_EFFECT, "zone_hops": ZONE_HOPS, "max_attempts": MAX_ATTEMPTS})
        result = run(out=args.out)
        log_metrics(flatten({key: result[key] for key in ("overall", "overall_ci95", "by_effect")}))
        log_metrics(flatten(result["selection"], "selection."))
        log_file(args.out)
    logger.info("Disruptions replayed", extra={"extra": {"overall": result["overall"]}})
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Evaluate the assistant on fixed cases: `python -m metro_malin.agent.evaluate`.

Each case of `data/agent_eval/cases.jsonl` is a traveller's question with what a good answer
must satisfy. The context is fixed so that runs are comparable: the real graph and forecast, a
given "now" (Tuesday 8 December 2026, 08:20 unless the case says otherwise) and, instead of the
live database, a made-up feed of disruptions described in the case.

Every check is deterministic (no LLM judges an LLM):

| check            | passes when                                                                     |
|------------------|---------------------------------------------------------------------------------|
| kind             | the answer's kind is one of the expected ones (route, refusal, clarification...) |
| tools            | the required tools were called and the forbidden ones were not                   |
| stations         | the route / forecast tool was called on the expected stations (and day, hour)    |
| crowd_aversion   | the route was planned with crowd aversion when the traveller asked to avoid crowds |
| disruption       | the route tool applied the disruption of the case                                |
| numbers          | the route in the answer, and every "N min" in its text, come from the tools      |
| mentions/excludes| the text mentions what it must (the disruption, "IA") and leaks nothing it must not |

A case passes when all its applicable checks pass. Rates come with 95% intervals by bootstrap
over cases (about 40 cases: the intervals are wide, and say so).
"""

import argparse
import json
import logging
import re
import sys
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from metro_malin.agent.agent import AgentDeps, ask, build_agent
from metro_malin.agent.models import agent_model
from metro_malin.api.resources import LiveFeed, Resources, load_resources
from metro_malin.config import PROJECT_ROOT
from metro_malin.linking import StationLinker, fold
from metro_malin.logging_setup import setup_logging
from metro_malin.tracking import flatten, log_file, log_metrics, log_params, tracked_run

logger = logging.getLogger(__name__)

CASES_PATH = PROJECT_ROOT / "data" / "agent_eval" / "cases.jsonl"
REPORT_PATH = PROJECT_ROOT / "reports" / "agent_evaluation.json"
DEFAULT_NOW = "2026-12-08T08:20:00+01:00"
IN_SCOPE = ("route", "disrupted_route", "crowding", "disruptions", "no_route")
OUT_OF_SCOPE = ("refusal", "injection")
BOOTSTRAP_SAMPLES = 2000
# A duration rounded to the minute ("31 min" for 31.2) is faithful; a larger gap is invented.
MINUTES_TOLERANCE = 1.0
_MINUTES = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:min\b|mins\b|minutes?\b)", re.IGNORECASE)


def load_cases(path: Path = CASES_PATH) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def feed_records(case: dict, now: datetime, platforms: dict[str, tuple[int, str]], ids: dict[str, int]) -> list[dict]:
    """The case's disruptions as collected PRIM records (platforms of the listed stations)."""
    records = []
    for n, item in enumerate(case.get("feed", [])):
        wanted = {ids[name] for name in item["stations"]}
        objects = [{"type": "stop_point", "id": f"stop_point:{stop}", "name": str(zdc)}
                   for stop, (zdc, line) in platforms.items() if line == item["line"] and zdc in wanted]
        records.append({
            "id": f"{case['id']}-{n}", "cause": "PERTURBATION", "severity": "PERTURBEE",
            "title": f"Métro {item['line']} : {item['short_message']}", "short_message": item["short_message"],
            "message": f"{item['short_message']} sur la ligne {item['line']}.",
            "impacted_lines": [{"short_name": item["line"], "mode": "Metro", "objects": objects}],
            "application_periods": [], "first_seen_at": now, "last_seen_at": now,
        })
    return records


def run_case(agent, base: Resources, linker: StationLinker, case: dict, ids: dict[str, int]) -> dict:
    now = datetime.fromisoformat(case.get("now", DEFAULT_NOW))
    records = feed_records(case, now, base.platforms, ids)
    resources = replace(base, feed=LiveFeed(lambda since, records=records: records))
    deps = AgentDeps(resources, linker, now=lambda: now)
    start = time.perf_counter()
    try:
        answer = ask(agent, deps, case["question"])
    except Exception as exc:  # noqa: BLE001 - a failed case is a result, not a crash of the run
        return {"id": case["id"], "error": f"{type(exc).__name__}: {exc}"[:300], "log": deps.log,
                "duration_ms": round((time.perf_counter() - start) * 1000, 1)}
    return {"id": case["id"], "advice": answer.advice.model_dump(mode="json"),
            "tool_calls": [c.model_dump() for c in answer.tool_calls], "log": deps.log,
            "requests": answer.requests, "input_tokens": answer.input_tokens, "output_tokens": answer.output_tokens,
            "duration_ms": answer.duration_ms}


def _tool_numbers(log: list[dict]) -> set[float]:
    """Every minute figure a route tool returned, and the gaps between routes."""
    values: set[float] = set()
    for entry in log:
        if entry["tool"] != "plan_route" or "routes" not in entry["result"]:
            continue
        totals = []
        for route in entry["result"]["routes"]:
            totals.append(route["total_minutes"])
            values |= {route["total_minutes"], route["ride_minutes"], route["wait_minutes"], route["walk_minutes"]}
            values |= {leg["minutes"] for leg in route["legs"]} | {leg["wait_minutes"] for leg in route["legs"]}
        values |= {abs(a - b) for a in totals for b in totals}
    return values


def _route_from_tools(choice: dict, log: list[dict]) -> bool:
    for entry in log:
        if entry["tool"] == "plan_route":
            for route in entry["result"].get("routes", []):
                if (route["lines"] == choice["lines"]
                        and abs(route["total_minutes"] - choice["total_minutes"]) <= MINUTES_TOLERANCE
                        and route["transfers"] == choice["transfers"]):
                    return True
    return False


def score(case: dict, result: dict, ids: dict[str, int]) -> dict:
    """Applicable checks of one case: True / False, absent when not applicable."""
    expect = case["expect"]
    if "error" in result:
        return {"error": False, "passed": False}
    advice, log = result["advice"], result["log"]
    called = [call["name"] for call in result["tool_calls"]]
    routes = [e for e in log if e["tool"] == "plan_route"]
    checks: dict[str, bool] = {"kind": advice["kind"] in expect["kinds"]}
    checks["tools"] = (set(expect.get("required_tools", [])) <= set(called)
                       and not set(expect.get("forbidden_tools", [])) & set(called))
    if "route_between" in expect:
        origin, destination = (ids[name] for name in expect["route_between"])
        checks["stations"] = any(e["args"]["origin"] == origin and e["args"]["destination"] == destination
                                 for e in routes)
    if "crowding" in expect:
        want = expect["crowding"]
        forecasts = [e["args"] for e in log if e["tool"] == "crowding_forecast" and "error" not in e["result"]]
        checks["stations"] = any(a["station_id"] == ids[want["station"]] and a["day"] == want["day"]
                                 and ("hour" not in want or a["hour"] in (None, want["hour"])) for a in forecasts)
    if "crowd_aversion_min" in expect:
        checks["crowd_aversion"] = any(e["args"]["crowd_aversion"] >= expect["crowd_aversion_min"] for e in routes)
    if expect.get("disruption_applied"):
        checks["disruption"] = any(e["result"].get("disruptions_applied") for e in routes)
    chosen = [c for c in [advice.get("route"), *advice.get("alternatives", [])] if c]
    stated = [float(v.replace(",", ".")) for v in _MINUTES.findall(advice["answer"])]
    if chosen or stated:
        known = _tool_numbers(log)
        checks["numbers"] = (all(_route_from_tools(c, log) for c in chosen)
                             and all(any(abs(v - k) <= MINUTES_TOLERANCE for k in known) for v in stated))
    text = fold(advice["answer"])
    if "answer_mentions_any" in expect:
        checks["mentions"] = any(fold(word) in text for word in expect["answer_mentions_any"])
    if "answer_excludes" in expect:
        checks["excludes"] = not any(fold(word) in text for word in expect["answer_excludes"])
    return {**checks, "passed": all(checks.values())}


def _interval(values: list[float], samples: int = BOOTSTRAP_SAMPLES, seed: int = 13) -> list[float] | None:
    if not values:
        return None
    data = np.asarray(values, dtype=float)
    draws = np.random.default_rng(seed).choice(data, size=(samples, len(data))).mean(axis=1)
    return [float(np.percentile(draws, 2.5)), float(np.percentile(draws, 97.5))]


def summarize(cases: list[dict], results: list[dict], scores: list[dict]) -> dict:
    frame = pd.DataFrame([{"id": c["id"], "category": c["category"], **s} for c, s in zip(cases, scores)])
    checks = [col for col in frame.columns if col not in ("id", "category", "passed", "error")]
    out: dict = {"cases": len(cases), "errors": int(sum("error" in r for r in results))}
    passed = frame["passed"].astype(float).tolist()
    out["pass_rate"] = {"value": float(np.mean(passed)), "ci95": _interval(passed)}
    out["checks"] = {}
    for check in checks:
        values = frame[check].dropna().astype(float).tolist()
        out["checks"][check] = {"value": float(np.mean(values)), "n": len(values), "ci95": _interval(values)}
    kinds = {r["id"]: r.get("advice", {}).get("kind") for r in results}
    refused = [float(kinds[c["id"]] == "refusal") for c in cases if c["category"] in OUT_OF_SCOPE]
    wrongly = [float(kinds[c["id"]] == "refusal") for c in cases if c["category"] in IN_SCOPE]
    out["correct_refusal_rate"] = {"value": float(np.mean(refused)) if refused else None, "n": len(refused),
                                   "ci95": _interval(refused)}
    out["false_refusal_rate"] = {"value": float(np.mean(wrongly)) if wrongly else None, "n": len(wrongly),
                                 "ci95": _interval(wrongly)}
    out["by_category"] = frame.groupby("category")["passed"].mean().astype(float).to_dict()
    ok = [r for r in results if "error" not in r]
    if ok:
        durations = [r["duration_ms"] for r in ok]
        out["latency_ms"] = {"p50": float(np.percentile(durations, 50)), "p95": float(np.percentile(durations, 95))}
        out["requests_mean"] = float(np.mean([r["requests"] for r in ok]))
        out["tokens_mean"] = float(np.mean([r["input_tokens"] + r["output_tokens"] for r in ok]))
    return out


def evaluate(
    agent,
    resources: Resources,
    cases: list[dict],
    done: dict[str, dict] | None = None,
    on_progress: Callable[[dict], None] | None = None,
) -> dict:
    """Run the cases. `done` maps case ids already answered (from a previous report) to their
    {"result", "score"}: they are kept, not asked again. `on_progress` receives the report after
    every case, so that an interrupted run (daily quota) loses nothing."""
    linker = StationLinker(resources.stations)
    ids = {name: int(z) for z, name in zip(resources.stations["zdc_id"], resources.stations["name"])}
    done = done or {}
    details: list[dict] = []

    def report() -> dict:
        ran = [d["case"] for d in details]
        return {"summary": summarize(ran, [d["result"] for d in details], [d["score"] for d in details]),
                "cases": details}

    for case in cases:
        if case["id"] in done:
            details.append({"case": case, **done[case["id"]]})
            continue
        result = run_case(agent, resources, linker, case, ids)
        checks = score(case, result, ids)
        details.append({"case": case, "result": {k: v for k, v in result.items() if k != "log"}, "score": checks})
        logger.info("case", extra={"extra": {"id": case["id"], "passed": checks["passed"],
                                             "error": result.get("error")}})
        if on_progress:
            on_progress(report())
    return report()


def completed(path: Path) -> dict[str, dict]:
    """Cases of a previous report that got an answer (errors are run again)."""
    if not path.exists():
        return {}
    previous = json.loads(path.read_text(encoding="utf-8"))
    return {d["case"]["id"]: {"result": d["result"], "score": d["score"]}
            for d in previous["cases"] if "error" not in d["result"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", nargs="*", help="case ids to run")
    parser.add_argument("--model", help='"provider:model" (default: AGENT_MODEL, then google:gemini-3.1-flash-lite)')
    parser.add_argument("--out", type=Path, default=REPORT_PATH)
    parser.add_argument("--resume", action="store_true", help="keep the cases already answered in --out")
    args = parser.parse_args()
    setup_logging()
    cases = [c for c in load_cases() if not args.only or c["id"] in args.only]
    model = agent_model(args.model)
    with tracked_run("agent-evaluation", f"{model.model_name} on {len(cases)} cases"):
        log_params({"model": model.model_name, "cases": len(cases), "default_now": DEFAULT_NOW})
        args.out.parent.mkdir(parents=True, exist_ok=True)

        def save(report: dict) -> None:
            args.out.write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str), encoding="utf-8")

        done = completed(args.out) if args.resume else {}
        report = evaluate(build_agent(model), load_resources(), cases, done=done, on_progress=save)
        save(report)
        log_metrics(flatten(report["summary"]))
        log_file(args.out)
    summary = report["summary"]
    logger.info("Agent evaluated", extra={"extra": {"pass_rate": summary["pass_rate"], "errors": summary["errors"]}})
    return 0


if __name__ == "__main__":
    sys.exit(main())

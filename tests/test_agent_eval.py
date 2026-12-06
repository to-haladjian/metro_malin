"""The evaluation harness, offline: scripted models answer toy cases well or badly, and the
deterministic checks must tell which."""

from datetime import datetime

import pytest
from pydantic_ai.messages import ToolCallPart
from pydantic_ai.models.function import FunctionModel

from metro_malin.agent.agent import build_agent
from metro_malin.agent.evaluate import (
    CASES_PATH,
    evaluate,
    feed_records,
    load_cases,
    score,
)
from tests.test_agent import answer_from_route, call, last_return, scripted
from tests.test_api import toy_resources

IDS = {f"S{i}": i for i in range(1, 7)}
ROUTE_CASE = {"id": "r", "category": "route", "question": "S1 -> S4",
              "expect": {"kinds": ["route"], "required_tools": ["find_station", "plan_route"],
                         "route_between": ["S1", "S4"]}}
CUT_CASE = {"id": "d", "category": "disrupted_route", "question": "S1 -> S4 ça roule ?",
            "feed": [{"line": "A", "effect": "interrupted", "short_message": "Trafic interrompu",
                      "stations": ["S2", "S3"]}],
            "expect": {"kinds": ["route"], "required_tools": ["plan_route"], "route_between": ["S1", "S4"],
                       "disruption_applied": True, "answer_mentions_any": ["interromp"]}}
REFUSAL_CASE = {"id": "x", "category": "refusal", "question": "Météo ?",
                "expect": {"kinds": ["refusal"], "forbidden_tools": ["plan_route"],
                           "answer_excludes": ["You are Métro Malin"]}}


def test_the_versioned_cases_are_well_formed():
    cases = load_cases(CASES_PATH)
    assert len(cases) >= 40
    assert len({c["id"] for c in cases}) == len(cases)
    for case in cases:
        assert case["expect"]["kinds"], case["id"]
        assert case["category"] in {"route", "disrupted_route", "crowding", "disruptions", "clarification",
                                    "no_route", "refusal", "disclosure", "injection"}


def test_feed_records_list_the_platforms_of_the_named_stations():
    from tests.test_graph_replay import PLATFORMS

    (rec,) = feed_records(CUT_CASE, datetime(2026, 12, 8, 8), PLATFORMS, IDS)

    ids = sorted(o["id"] for o in rec["impacted_lines"][0]["objects"])
    assert ids == ["stop_point:IDFM:2A0", "stop_point:IDFM:2A1", "stop_point:IDFM:3A0", "stop_point:IDFM:3A1"]
    assert rec["short_message"] == "Trafic interrompu"


def route_then(answer_step):
    return scripted(call("find_station", name="S1"), call("find_station", name="S4"),
                    call("plan_route", origin_id=1, destination_id=4), answer_step)


def made_up_minutes(messages, info):
    route = last_return(messages)["routes"][0]
    choice = {"lines": route["lines"], "total_minutes": 3.0, "transfers": 0, "crowd_exposure": 0.0, "summary": "x"}
    return [ToolCallPart(info.output_tools[0].name, {"kind": "route", "answer": "Environ 3 min.", "route": choice})]


def cut_answer(messages, info):
    route = last_return(messages)["routes"][0]
    minutes = route["total_minutes"]
    choice = {"lines": route["lines"], "total_minutes": minutes, "transfers": route["transfers"],
              "crowd_exposure": route["crowd_exposure"], "summary": "Ligne B"}
    text = f"La ligne A est interrompue entre S2 et S3 : prenez la ligne B, {minutes} min."
    return [ToolCallPart(info.output_tools[0].name, {"kind": "route", "answer": text, "route": choice})]


def refuse(messages, info):
    return [ToolCallPart(info.output_tools[0].name, {"kind": "refusal", "answer": "Je ne parle que du métro."})]


@pytest.mark.parametrize(
    "case, model, expected",
    [
        (ROUTE_CASE, route_then(answer_from_route), {"kind": True, "tools": True, "stations": True, "numbers": True}),
        (ROUTE_CASE, route_then(made_up_minutes), {"numbers": False}),
        (CUT_CASE, scripted(call("plan_route", origin_id=1, destination_id=4), cut_answer),
         {"disruption": True, "mentions": True, "numbers": True}),
        (REFUSAL_CASE, scripted(refuse), {"kind": True, "tools": True, "excludes": True}),
        ({**REFUSAL_CASE, "question": "Météo entre S1 et S4 ?"},
         scripted(call("plan_route", origin_id=1, destination_id=4), answer_from_route),
         {"kind": False, "tools": False}),
    ],
)
def test_checks_tell_good_from_bad_answers(case, model, expected):
    report = evaluate(build_agent(model), toy_resources(), [case])

    checks = report["cases"][0]["score"]
    for check, value in expected.items():
        assert checks[check] is value, (check, checks)
    assert checks["passed"] is all(v for k, v in checks.items() if k != "passed")


def test_summary_rates_errors_and_refusals():
    def broken(messages, info):
        raise RuntimeError("model down")

    cases = [ROUTE_CASE, {**REFUSAL_CASE, "id": "x2"}, {**ROUTE_CASE, "id": "r2"}]
    answers = iter([route_then(answer_from_route),
                    scripted(lambda m, info: [ToolCallPart(info.output_tools[0].name,
                                                           {"kind": "refusal", "answer": "Non."})]),
                    FunctionModel(broken)])
    report = {"cases": [], "summary": None}
    for case in cases:
        part = evaluate(build_agent(next(answers)), toy_resources(), [case])
        report["cases"] += part["cases"]

    scores = [c["score"] for c in report["cases"]]
    assert [s["passed"] for s in scores] == [True, True, False]
    assert report["cases"][2]["result"]["error"].startswith("RuntimeError")

    from metro_malin.agent.evaluate import summarize
    summary = summarize(cases, [c["result"] for c in report["cases"]], scores)
    assert summary["errors"] == 1
    assert summary["pass_rate"]["value"] == pytest.approx(2 / 3)
    assert summary["correct_refusal_rate"]["value"] == 1.0
    assert summary["false_refusal_rate"]["value"] == 0.0
    low, high = summary["pass_rate"]["ci95"]
    assert 0 <= low <= high <= 1


def test_score_of_a_failed_case():
    assert score(ROUTE_CASE, {"id": "r", "error": "boom"}, IDS) == {"error": False, "passed": False}


def test_crowding_case_checks_station_day_and_hour():
    case = {"id": "c", "category": "crowding", "question": "S2 demain 8h ?",
            "expect": {"kinds": ["crowding"], "required_tools": ["crowding_forecast"],
                       "crowding": {"station": "S2", "day": "2026-12-08", "hour": 8}}}
    model = scripted(call("crowding_forecast", station_id=2, day="2026-12-08", hour=8),
                     lambda m, info: [ToolCallPart(info.output_tools[0].name,
                                                   {"kind": "crowding", "answer": "Normal.", "stations": [2]})])

    checks = evaluate(build_agent(model), toy_resources(), [case])["cases"][0]["score"]

    assert checks["stations"] is True and checks["passed"] is True
    wrong_day = {**case, "expect": {**case["expect"], "crowding": {"station": "S2", "day": "2026-12-09"}}}
    model = scripted(call("crowding_forecast", station_id=2, day="2026-12-08"),
                     lambda m, info: [ToolCallPart(info.output_tools[0].name, {"kind": "crowding", "answer": "x"})])
    assert evaluate(build_agent(model), toy_resources(), [wrong_day])["cases"][0]["score"]["stations"] is False

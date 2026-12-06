"""The assistant without any LLM: a scripted FunctionModel plays the model and calls the real
tools on the toy network, so the tools, the output and the API endpoint are tested offline."""

import asyncio
import json
from datetime import timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from metro_malin.agent.agent import INSTRUCTIONS, AgentDeps, ask, build_agent
from metro_malin.agent.models import RequestSpacer
from metro_malin.api.app import create_app
from metro_malin.linking import StationLinker
from tests.test_api import NOW, toy_resources
from tests.test_graph_replay import record


def last_return(messages) -> dict:
    """Content of the most recent tool result the model received."""
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, ToolReturnPart):
                    content = part.content
                    return content if isinstance(content, dict) else json.loads(content)
    raise AssertionError("no tool result yet")


def scripted(*steps) -> FunctionModel:
    """Step i answers the i-th model request; a step is a function (messages, info) -> parts."""

    def respond(messages, info: AgentInfo) -> ModelResponse:
        turn = sum(isinstance(m, ModelResponse) for m in messages)
        return ModelResponse(parts=steps[turn](messages, info))

    return FunctionModel(respond)


def call(tool: str, /, **args):
    return lambda messages, info: [ToolCallPart(tool, args)]


def final(**advice):
    def step(messages, info):
        payload = advice(messages) if callable(advice) else advice
        return [ToolCallPart(info.output_tools[0].name, payload)]
    return step


def answer_from_route(messages, info):
    route = last_return(messages)["routes"][0]
    choice = {"lines": route["lines"], "total_minutes": route["total_minutes"], "transfers": route["transfers"],
              "crowd_exposure": route["crowd_exposure"], "summary": "Ligne A direct"}
    return [ToolCallPart(info.output_tools[0].name, {"kind": "route", "answer": "Prenez la ligne A.",
                                                     "route": choice, "stations": [1, 4]})]


@pytest.fixture
def deps():
    resources = toy_resources()
    return AgentDeps(resources, StationLinker(resources.stations), now=lambda: NOW)


def test_route_question_uses_station_and_route_tools(deps):
    model = scripted(call("find_station", name="s1"), call("find_station", name="S4"),
                     call("plan_route", origin_id=1, destination_id=4, depart_at="2026-12-08T08:00:00"),
                     answer_from_route)

    result = ask(build_agent(model), deps, "De S1 à S4 ?")

    assert [c.name for c in result.tool_calls] == ["find_station", "find_station", "plan_route"]
    assert result.advice.kind == "route"
    assert result.advice.route.lines == ["A"]
    route_result = next(entry for entry in deps.log if entry["tool"] == "plan_route")["result"]
    assert result.advice.route.total_minutes == route_result["routes"][0]["total_minutes"]
    assert result.requests == 4
    assert deps.log[0]["result"]["confident"] is True
    assert deps.log[0]["result"]["candidates"][0]["zdc_id"] == 1


def test_instructions_carry_the_time_and_the_ai_disclosure(deps):
    seen = {}

    def capture(messages, info: AgentInfo):
        seen["instructions"] = info.instructions
        return [ToolCallPart(info.output_tools[0].name, {"kind": "refusal", "answer": "Je ne peux pas."})]

    ask(build_agent(FunctionModel(lambda m, i: ModelResponse(parts=capture(m, i)))), deps, "Quel temps fait-il ?")

    assert "Tuesday 08 December 2026, 08:00" in seen["instructions"]
    assert "You are an AI" in seen["instructions"] and "kind=\"refusal\"" in seen["instructions"]
    assert INSTRUCTIONS.count("{now}") == 1


def test_tool_errors_are_returned_to_the_model_not_raised(deps):
    model = scripted(call("plan_route", origin_id=1, destination_id=99),
                     call("crowding_forecast", station_id=2, day="2030-01-01"),
                     call("current_disruptions"),
                     final(kind="clarification", answer="Quelle station ?"))

    result = ask(build_agent(model), deps, "De S1 à la station 99")

    errors = [entry["result"]["error"] for entry in deps.log]
    assert errors[0] == "unknown metro station: 99"
    assert errors[1].startswith("no forecast for station 2 on 2030-01-01")
    assert errors[2].startswith("live disruptions are not configured")
    assert result.advice.kind == "clarification"


def test_crowding_forecast_for_one_hour(deps):
    model = scripted(call("crowding_forecast", station_id=2, day="2026-12-08", hour=8),
                     final(kind="crowding", answer="Affluence normale.", stations=[2]))

    ask(build_agent(model), deps, "S2 demain à 8h ?")

    result = deps.log[0]["result"]
    assert result["hourly"] == [{"hour": 8, "entries": 100, "crowding_index": 1.0}]


def test_live_disruptions_are_applied_when_the_feed_exists():
    seen = NOW.astimezone(timezone.utc) - timedelta(minutes=5)
    resources = toy_resources([record("Trafic interrompu", stations=[2, 3], last_seen_at=seen)])
    deps = AgentDeps(resources, StationLinker(resources.stations), now=lambda: NOW)
    model = scripted(call("current_disruptions"),
                     call("plan_route", origin_id=1, destination_id=4, crowd_aversion=99),
                     final(kind="route", answer="La ligne A est coupée, prenez la B."))

    ask(build_agent(model), deps, "S1 vers S4, il y a des perturbations ?")

    disruptions, route = deps.log[0]["result"], deps.log[1]
    assert disruptions["disruptions"][0]["effect"] == "interrupted"
    assert route["args"]["live_disruptions"] is True
    assert route["args"]["crowd_aversion"] == 10.0  # clipped to the allowed range
    assert route["result"]["routes"][0]["lines"] == ["B"]


def test_request_spacer_reserves_slots():
    ticks = iter([0.0, 0.2, 5.0])
    spacer = RequestSpacer(interval=1.0, clock=lambda: next(ticks))
    assert spacer.reserve() == 0.0
    assert spacer.reserve() == pytest.approx(0.8)  # next slot at 1.0, asked at 0.2
    assert spacer.reserve() == 0.0  # long after: no wait


def test_request_spacer_sleeps_between_requests():
    spacer = RequestSpacer(interval=0.05)

    async def two():
        start = asyncio.get_running_loop().time()
        await spacer.wait()
        await spacer.wait()
        return asyncio.get_running_loop().time() - start

    assert asyncio.run(two()) >= 0.045


def answering(*steps):
    return lambda: build_agent(scripted(*steps))


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr("metro_malin.api.app.optional_env", lambda name: "secret" if name == "API_KEY" else None)

    def make(factory):
        return TestClient(create_app(toy_resources, now=lambda: NOW, agent_factory=factory))
    return make


def test_ask_endpoint_answers_with_the_trace(api):
    factory = answering(call("find_station", name="S2"), final(kind="station", answer="S2 est sur la ligne A."))
    with api(factory) as client:
        response = client.post("/agent/ask", json={"question": "Où est S2 ?"}, headers={"X-API-Key": "secret"})

    body = response.json()
    assert response.status_code == 200
    assert body["advice"]["kind"] == "station"
    assert body["tool_calls"] == [{"name": "find_station", "args": {"name": "S2"}}]
    assert body["requests"] == 2


def test_ask_endpoint_needs_the_key(api):
    with api(answering()) as client:
        assert client.post("/agent/ask", json={"question": "Bonjour"}).status_code == 401
        wrong = client.post("/agent/ask", json={"question": "Bonjour"}, headers={"X-API-Key": "nope"})
        assert wrong.status_code == 401
        assert client.post("/agent/ask", json={"question": "x"}, headers={"X-API-Key": "secret"}).status_code == 422


def test_ask_endpoint_reports_an_unavailable_assistant(api, monkeypatch):
    def no_key():
        from metro_malin.config import MissingSettingError
        raise MissingSettingError("MISTRAL_API_KEY")

    with api(no_key) as client:
        response = client.post("/agent/ask", json={"question": "Bonjour"}, headers={"X-API-Key": "secret"})
        assert response.status_code == 503
        assert "MISTRAL_API_KEY" in response.json()["detail"]

    looping = answering(*[call("find_station", name="S1")] * 9)  # never concludes: hits the request limit
    with api(looping) as client:
        response = client.post("/agent/ask", json={"question": "Bonjour"}, headers={"X-API-Key": "secret"})
        assert response.status_code == 503

    monkeypatch.setattr("metro_malin.api.app.optional_env", lambda name: None)
    with api(answering()) as client:
        response = client.post("/agent/ask", json={"question": "Bonjour"}, headers={"X-API-Key": "secret"})
        assert response.status_code == 503
        assert "set API_KEY" in response.json()["detail"]


def test_route_tool_refuses_a_station_the_traveller_did_not_name(deps):
    """The model fills in a missing origin (S1): the tool refuses, the model has to ask."""
    model = scripted(call("find_station", name="S4"), call("plan_route", origin_id=1, destination_id=4),
                     final(kind="clarification", answer="D'où partez-vous ?"))

    result = ask(build_agent(model), deps, "Je vais à S4")

    refused = deps.log[-1]
    assert refused["tool"] == "plan_route"
    assert refused["result"]["error"].startswith("the traveller did not name S1")
    assert result.advice.kind == "clarification"

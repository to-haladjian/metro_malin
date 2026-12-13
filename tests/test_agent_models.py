"""Model choice, request spacing, retries after rate limits, compact tool results, resumed evaluation."""

import json

import pytest
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelRateLimitError
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from metro_malin.agent import models
from metro_malin.agent.agent import compact_disruption, compact_forecast, compact_routes
from metro_malin.agent.evaluate import completed, evaluate
from metro_malin.agent.models import RequestSpacer, SpacedModel, agent_model
from metro_malin.api import schemas, services
from tests.test_agent import answer_from_route, call, scripted
from tests.test_agent_eval import ROUTE_CASE
from tests.test_api import NOW, toy_resources


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setattr(models, "require_env", lambda name: f"fake-{name}")
    monkeypatch.setattr(models, "optional_env", lambda name: None)


def test_default_model_is_gemini_with_a_fallback_spaced_for_its_free_tier(keys):
    from pydantic_ai.models.fallback import FallbackModel

    model = agent_model()
    assert isinstance(model, SpacedModel)
    assert isinstance(model.wrapped, FallbackModel)
    assert [m.model_name for m in model.wrapped.models] == ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]
    assert model.spacer.interval == pytest.approx(4.2)
    # A mixed list is spaced for its strictest provider.
    assert agent_model("mistral,google").spacer.interval == pytest.approx(4.2)


def test_mistral_and_explicit_model_names(keys):
    model = agent_model("mistral:mistral-large-latest")
    assert model.model_name == "mistral-large-latest"
    assert model.spacer.interval == pytest.approx(1.1)
    assert agent_model("google").model_name == "gemini-3.1-flash-lite"


def test_unknown_provider_and_interval_override(keys, monkeypatch):
    with pytest.raises(ValueError, match="unknown model provider 'openai'"):
        agent_model("openai:gpt")
    monkeypatch.setattr(models, "optional_env", lambda name: "0.5" if name == "AGENT_MIN_INTERVAL_S" else None)
    assert agent_model().spacer.interval == 0.5


def test_spaced_model_retries_after_a_rate_limit():
    calls = []

    def flaky(messages, info):
        calls.append(1)
        if len(calls) < 3:
            raise ModelRateLimitError("fake", "slow down")
        return ModelResponse(parts=[TextPart("ok")])

    model = SpacedModel(FunctionModel(flaky), RequestSpacer(interval=0.0), retry_wait_s=0.0)

    assert Agent(model).run_sync("hello").output == "ok"
    assert len(calls) == 3


def test_spaced_model_also_retries_when_the_model_is_unavailable():
    from pydantic_ai.exceptions import ModelUnavailableError

    calls = []

    def busy_once(messages, info):
        calls.append(1)
        if len(calls) == 1:
            raise ModelUnavailableError("fake", "high demand")
        return ModelResponse(parts=[TextPart("ok")])

    model = SpacedModel(FunctionModel(busy_once), RequestSpacer(interval=0.0), retry_wait_s=0.0)
    assert Agent(model).run_sync("hello").output == "ok"
    assert len(calls) == 2


def test_spaced_model_gives_up_after_its_retries():
    def always(messages, info):
        raise ModelRateLimitError("fake", "slow down")

    model = SpacedModel(FunctionModel(always), RequestSpacer(interval=0.0), retry_wait_s=0.0)
    with pytest.raises(ModelRateLimitError):
        Agent(model).run_sync("hello")


@pytest.fixture
def route_response():
    resources = toy_resources()
    body = schemas.RouteRequest(origin=1, destination=6, depart_at="2026-12-08T08:00:00",
                                disruptions=[{"line": "A", "effect": "slowed"}])
    return services.plan_routes(resources, body, NOW).model_dump(mode="json")


def test_compact_routes_keeps_figures_and_one_line_per_step(route_response):
    compact = compact_routes(route_response)

    route = compact["routes"][0]
    assert set(route) == {"lines", "total_minutes", "ride_minutes", "wait_minutes", "walk_minutes", "transfers",
                          "crowd_exposure", "steps"}
    assert route["steps"][0].startswith("line B from S1 to S5 (1 stops")
    assert route["steps"][1].startswith("walk at S5")
    assert compact["disruptions_applied"] == [{"line": "A", "effect": "slowed", "where": "whole_line"}]
    assert len(json.dumps(compact)) < len(json.dumps(route_response)) / 2


def test_compact_disruption_with_stations_and_message():
    item = {"line": "4", "effect": "not_served", "scope": "station", "message": "x" * 500,
            "stations": [{"zdc_id": 1, "name": "Cité", "lines": ["4"]}]}
    assert compact_disruption(item) == {"line": "4", "effect": "not_served", "where": "station: Cité",
                                        "message": "x" * 200}


def test_compact_forecast_for_an_hour_or_a_day():
    forecast = services.station_forecast(toy_resources(), 2, NOW.date()).model_dump(mode="json")

    hour = compact_forecast(forecast, 8)
    day = compact_forecast(forecast, None)

    assert (hour["station"], hour["hour"], hour["crowding_index"]) == ("S2", 8, 1.0)
    assert "crowding_index_by_hour" not in hour
    assert min(day["crowding_index_by_hour"]) == 5 and day["busiest_hour"] == 5


def test_evaluation_resumes_and_saves_after_each_case(tmp_path):
    out = tmp_path / "report.json"
    saved = []
    first = evaluate(build(scripted(call("find_station", name="S1"), call("find_station", name="S4"),
                                    call("plan_route", origin_id=1, destination_id=4), answer_from_route)),
                     toy_resources(), [ROUTE_CASE], on_progress=saved.append)
    out.write_text(json.dumps(first))

    done = completed(out)
    second_case = {**ROUTE_CASE, "id": "r2"}

    resumed = evaluate(build(scripted(call("find_station", name="S1"), call("find_station", name="S4"),
                                      call("plan_route", origin_id=1, destination_id=4), answer_from_route)),
                       toy_resources(), [ROUTE_CASE, second_case], done=done)

    assert len(saved) == 1
    assert list(done) == ["r"]
    assert [d["case"]["id"] for d in resumed["cases"]] == ["r", "r2"]
    assert resumed["summary"]["pass_rate"]["value"] == 1.0
    assert completed(tmp_path / "missing.json") == {}


def build(model):
    from metro_malin.agent.agent import build_agent

    return build_agent(model)


def test_fallback_model_answers_when_the_first_is_unavailable():
    from pydantic_ai.exceptions import ModelUnavailableError
    from pydantic_ai.models.fallback import FallbackModel

    from metro_malin.agent.agent import AgentDeps, ask, build_agent
    from metro_malin.linking import StationLinker
    from tests.test_agent import final, scripted

    def busy(messages, info):
        raise ModelUnavailableError("first", "high demand")

    backup = scripted(final(kind="refusal", answer="Je ne parle que du métro."))
    backup = FunctionModel(backup.function, model_name="backup-model")
    model = SpacedModel(FallbackModel(FunctionModel(busy, model_name="first"), backup),
                        RequestSpacer(interval=0.0), retry_wait_s=0.0)
    resources = toy_resources()

    deps = AgentDeps(resources, StationLinker(resources.stations), now=lambda: NOW)
    answer = ask(build_agent(model), deps, "Météo ?")

    assert answer.advice.kind == "refusal"
    assert answer.model == "backup-model"


def test_all_models_busy_is_retried_then_raised():
    from pydantic_ai.exceptions import ModelUnavailableError
    from pydantic_ai.models.fallback import FallbackModel

    from metro_malin.agent.models import retryable

    calls = []

    def busy(messages, info):
        calls.append(1)
        raise ModelUnavailableError("m", "high demand")

    model = SpacedModel(FallbackModel(FunctionModel(busy), FunctionModel(busy)), RequestSpacer(interval=0.0),
                        retry_wait_s=0.0)
    with pytest.raises(BaseExceptionGroup) as raised:
        Agent(model).run_sync("hello")
    assert retryable(raised.value)
    assert len(calls) == 6  # 2 models x (1 try + 2 retries)
    assert not retryable(ValueError("bug"))

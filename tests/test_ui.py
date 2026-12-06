"""The Streamlit pages on the toy network at a fixed time (AppTest runs them headless)."""

from datetime import time, timedelta, timezone

import pytest
from streamlit.testing.v1 import AppTest

from metro_malin.agent.agent import build_agent
from metro_malin.ui import components, state
from tests.test_agent import call, final, scripted
from tests.test_api import NOW, toy_resources
from tests.test_graph_replay import record


def page(name: str) -> AppTest:
    app = AppTest.from_string(f"from metro_malin.ui.pages import {name}\n{name}.render()", default_timeout=30)
    return app.run()


@pytest.fixture
def toy(monkeypatch):
    def use(resources):
        monkeypatch.setattr(state, "loader", lambda: resources)
        monkeypatch.setattr(state, "clock", lambda: NOW)
        state._cached_resources.clear()
        return resources
    yield use
    state._cached_resources.clear()


def test_route_page_plans_on_submit(toy):
    seen = NOW.astimezone(timezone.utc) - timedelta(minutes=5)
    toy(toy_resources([record("Trafic interrompu", stations=[2, 3], last_seen_at=seen)]))
    app = page("route")
    assert not app.exception
    app.selectbox(key="origin").set_value(1)
    app.selectbox(key="destination").set_value(4)
    app.button[0].click().run()

    assert not app.exception
    assert "ligne A, trafic interrompu (S2 – S3)" in app.warning[0].value
    assert len(app.tabs) >= 1
    assert app.markdown[0].value.startswith("**Option 1 —")


def test_route_page_without_any_route(toy):
    toy(toy_resources())
    app = page("route")
    app.selectbox(key="origin").set_value(1)
    app.selectbox(key="destination").set_value(6)
    app.time_input[0].set_value(time(23, 30))
    app.button[0].click().run()

    assert "Aucun itinéraire en métro" in app.error[0].value


def test_crowding_page_shows_daily_figures_and_chart(toy):
    toy(toy_resources())
    app = page("crowding")

    assert not app.exception
    assert [m.label for m in app.metric] == ["Entrées prévues", "Jour très chargé (P90)", "En cas de grève"]
    assert app.metric[0].value == "1 200"


def test_crowding_page_without_forecast(toy):
    toy(toy_resources(with_forecast=False))
    assert "Aucune prévision" in page("crowding").warning[0].value


def test_disruptions_page_lists_and_explains(toy):
    seen = NOW.astimezone(timezone.utc) - timedelta(minutes=5)
    toy(toy_resources([record("Trafic interrompu", stations=[2, 3], last_seen_at=seen),
                       record("Information", line="B", last_seen_at=seen)]))
    app = page("disruptions")

    assert not app.exception
    texts = [m.value for m in app.markdown]
    assert any("trafic interrompu" in t and "S2 – S3" in t for t in texts)
    assert any("1 message(s) sans effet" in c.value for c in app.caption)


def test_disruptions_page_without_feed(toy):
    toy(toy_resources())
    assert "pas configuré" in page("disruptions").warning[0].value


def test_about_page_reads_the_reports(toy):
    toy(toy_resources())
    app = page("about")
    assert not app.exception
    assert any("Prévision d'affluence" in m.value for m in app.markdown)


def test_assistant_page_without_key(toy, monkeypatch):
    toy(toy_resources())
    monkeypatch.setattr(state, "assistant", lambda: None)
    app = page("assistant")
    assert "intelligence artificielle" in app.info[0].value
    assert "GEMINI_API_KEY" in app.warning[0].value


def test_assistant_page_answers_and_shows_tools(toy, monkeypatch):
    toy(toy_resources())
    model = scripted(call("find_station", name="S2"), final(kind="station", answer="S2 est sur la ligne A."))
    agent = build_agent(model)
    monkeypatch.setattr(state, "assistant", lambda: agent)
    app = page("assistant")
    app.chat_input[0].set_value("Où est S2 ?").run()

    assert not app.exception
    assert any("S2 est sur la ligne A." in m.value for m in app.markdown)
    assert app.session_state["chat"][0] == {"role": "user", "text": "Où est S2 ?"}


def test_crowd_levels_and_line_colours():
    assert components.crowd_level(None) == (components.NEUTRAL, "inconnu")
    assert components.crowd_level(0.2)[1] == "calme"
    assert components.crowd_level(1.0)[1] == "chargé"
    assert components.crowd_level(3.0)[1] == "très chargé"
    resources = toy_resources()
    assert components.line_color(resources, "A") == (components.NEUTRAL, "#FFFFFF")
    assert "background:#9AA3AE" in components.line_badge(resources, "A")
    assert components._hex_rgb("#257DE0") == [37, 125, 224]

"""Disruptions placed from the message text, the stored LLM extractions and the extraction job,
on the toy network of test_graph_route (lines A: 1-2-3-4, B: 1-5-4, C: 5-6) with real-looking names."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

from metro_malin.api.resources import Resources
from metro_malin.collect.prim import parse_disruptions
from metro_malin.collect.store import (
    disruption_records,
    extractions,
    init_db,
    message_key,
    save_extraction,
    upsert_disruptions,
)
from metro_malin.graph.disruptions import DisruptionMappingError, LineDisruption, changes_for
from metro_malin.graph.route import Network
from metro_malin.graph.text_disruptions import LineLinkers, metro_lines, place_from_text
from metro_malin.nlp.live import extract_pending, pending_messages
from metro_malin.nlp.schema import Annotation, Span
from tests.test_graph_replay import PLATFORMS, SEEN, record
from tests.test_graph_route import toy_tables
from tests.test_scripts import load_script

NAMES = ["Javel", "Bir-Hakeim", "Passy", "Trocadéro", "Nation", "Bercy"]
INTERRUPTED_AND_REST = ("Trafic interrompu entre Bir-Hakeim et Passy et perturbé sur le reste de la ligne "
                        "en raison d'un incident technique à Javel.")


@pytest.fixture(scope="module")
def resources() -> Resources:
    edges, headways, stations = toy_tables()
    stations = stations.assign(name=NAMES, lines=["A|B", "A", "A", "A|B", "B|C", "C"])
    return Resources(Network.from_tables(edges, headways, stations), stations, PLATFORMS)


@pytest.fixture(scope="module")
def linkers(resources) -> LineLinkers:
    return LineLinkers(resources.stations)


def annotation(*spans) -> Annotation:
    return Annotation(spans=[Span(label=label, text=text, effect=effect) for label, text, effect in spans])


def test_names_are_linked_among_the_stations_of_the_line(linkers):
    assert linkers.zdc("Bir Hakeim", "A") == 2
    assert linkers.zdc("trocadero", "B") == 4
    assert linkers.zdc("Passy", "B") is None  # not on line B
    assert linkers.zdc("Gare du Nord", "A") is None
    assert linkers.zdc(None, "A") is None


def test_metro_lines_of_a_record():
    mixed = record("Trafic perturbé", line="A")
    mixed["impacted_lines"] += [{"short_name": "B", "mode": "Metro"}, {"short_name": "64", "mode": "Bus"},
                                {"short_name": "A", "mode": "Metro"}]
    assert metro_lines(mixed) == ["A", "B"]


def test_section_and_rest_of_line_are_both_placed(resources, linkers):
    text = annotation(("FROM", "Bir-Hakeim", "interrupted"), ("TO", "Passy", None),
                      ("WHOLE_LINE", "sur le reste de la ligne", "disrupted"), ("INCIDENT_AT", "Javel", None))

    placed = place_from_text(record("Trafic interrompu"), text, linkers, resources.network.graph, "llm")

    assert [p.disruption for p in placed] == [LineDisruption("A", "interrupted", from_zdc=2, to_zdc=3),
                                              LineDisruption("A", "disrupted")]
    assert placed[0].stations == (2, 3)  # Javel, the incident place, is not an impact
    assert {p.placed_by for p in placed} == {"llm"}
    changes = changes_for(resources.network.graph, [p.disruption for p in placed])
    assert ((2, "A"), (3, "A")) in changes.blocked
    assert changes.ride_factor[((1, "A"), (2, "A"))] == pytest.approx(1.3)


def test_unplaceable_impacts_are_left_out(resources, linkers):
    text = annotation(("STATION", "Passy", "train_held"), ("DIRECTION", "Trocadéro", None),
                      ("STATION", "Gare du Nord", "not_served"),  # not a station of the line
                      ("STATION", "Javel", "access_closed"),  # trains still stop
                      ("FROM", "Javel", "slowed"), ("TO", "Javel", None),  # not a section
                      ("STATION", "Passy", "train_held"))  # same impact twice

    placed = place_from_text(record("Train stationne"), text, linkers, resources.network.graph, "rules")

    assert [p.disruption for p in placed] == [LineDisruption("A", "train_held", station_zdc=3)]


def test_an_impact_is_placed_on_every_metro_line_serving_it(resources, linkers):
    both = record("Trafic perturbé", line="A")
    both["impacted_lines"].append({"short_name": "B", "mode": "Metro", "objects": []})
    text = annotation(("STATION", "Trocadéro", "not_served"), ("STATION", "Passy", "not_served"))

    placed = place_from_text(both, text, linkers, resources.network.graph, "llm")

    assert sorted((p.line, p.disruption.station_zdc) for p in placed) == [("A", 3), ("A", 4), ("B", 4)]


@pytest.mark.parametrize("text, rec", [
    (annotation(("INCIDENT_AT", "Javel", None)), record("Trafic perturbé")),
    (annotation(("WHOLE_LINE", "sur toute la ligne", "disrupted")), record("Trafic perturbé", mode="Bus")),
])
def test_nothing_placeable_raises(resources, linkers, text, rec):
    with pytest.raises(DisruptionMappingError):
        place_from_text(rec, text, linkers, resources.network.graph, "llm")


def test_live_placement_prefers_stored_llm_then_rules_then_structured_fields(resources):
    stored = record("Trafic perturbé", message="Texte quelconque.", extraction={
        "method": "llm", "annotation": annotation(("STATION", "Passy", "not_served")).model_dump()})
    by_rules = record("Trafic interrompu", stations=[1, 2], message=INTERRUPTED_AND_REST)
    unreadable = record("Trafic interrompu", stations=[1, 2], message="Texte sans lieu.")
    no_text = record("Trafic interrompu", stations=[1, 2], message=None)

    assert [(p.placed_by, p.disruption) for p in resources.place_record(stored)] == [
        ("llm", LineDisruption("A", "not_served", station_zdc=3))]
    assert [(p.placed_by, p.disruption.scope) for p in resources.place_record(by_rules)] == [
        ("rules", "segment"), ("rules", "whole_line")]
    for structured in (unreadable, no_text):
        assert [(p.placed_by, p.disruption) for p in resources.place_record(structured)] == [
            ("prim", LineDisruption("A", "interrupted", from_zdc=1, to_zdc=2))]


@pytest.fixture
def collected(engine, sample_payload):
    init_db(engine)
    with Session(engine) as session, session.begin():
        upsert_disruptions(session, parse_disruptions(sample_payload), seen_at=SEEN)
    return [r for r in disruption_records(engine, mode="Metro") if r["message"]]


def test_extractions_are_stored_once_per_text_and_attached_to_records(engine, collected):
    message = collected[0]["message"]
    with Session(engine) as session, session.begin():
        save_extraction(session, message, {"spans": []}, method="llm", model="m1", at=SEEN)
    with Session(engine) as session, session.begin():  # a second extraction replaces the first
        save_extraction(session, message, {"spans": [], "cause": "works"}, method="llm", model="m2", at=SEEN)

    assert extractions(engine, [message_key(message), message_key("other")]) == {
        message_key(message): {"annotation": {"spans": [], "cause": "works"}, "method": "llm", "model": "m2"}}
    records = disruption_records(engine, mode="Metro", with_extractions=True)
    assert all(("extraction" in r) == (r["message"] == message) for r in records)


def test_pending_messages_skip_extracted_texts(engine, collected):
    first = pending_messages(engine, since=SEEN - timedelta(hours=1))
    assert len({message_key(r["message"]) for r in first}) == len(first) > 0
    with Session(engine) as session, session.begin():
        save_extraction(session, first[0]["message"], {}, method="llm", model=None, at=SEEN)
    assert len(pending_messages(engine, since=SEEN - timedelta(hours=1))) == len(first) - 1
    assert pending_messages(engine, since=SEEN + timedelta(hours=1)) == []


def test_extraction_job_respects_budget_failures_and_stops(engine, sample_payload):
    init_db(engine)
    metro = next(r for r in parse_disruptions(sample_payload) if metro_lines(r.model_dump()))
    copies = [metro.model_copy(update={"id": f"copy-{i}", "message": f"{metro.message} ({i})"}) for i in range(4)]
    with Session(engine) as session, session.begin():
        upsert_disruptions(session, copies, seen_at=SEEN)
    since = SEEN - timedelta(hours=1)
    total = len(pending_messages(engine, since))
    assert total == 4
    calls = []

    def flaky(title, message):
        calls.append(message)
        if len(calls) == 2:
            raise ValueError("bad output")
        return Annotation(cause="works")

    run = extract_pending(engine, flaky, model="fake", since=since, now=SEEN, budget=3)
    assert (run.pending, run.extracted, run.failed, run.stopped) == (total, 2, 1, None)

    def busy(title, message):
        raise TimeoutError("quota")

    stopped = extract_pending(engine, busy, model="fake", since=since, now=SEEN,
                              stop_on=lambda exc: isinstance(exc, TimeoutError))
    assert (stopped.extracted, stopped.failed, stopped.stopped) == (0, 0, "TimeoutError")
    stored = extractions(engine, [message_key(m) for m in calls])
    assert [v["annotation"]["cause"] for v in stored.values()] == ["works", "works"]


@pytest.fixture
def no_dotenv(monkeypatch):
    monkeypatch.setattr("metro_malin.config.load_dotenv", lambda: None)


def test_extract_script_exit_codes(no_dotenv, monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert load_script("extract_messages").main([]) == 2

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'collect.db'}")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("AGENT_MODEL", raising=False)
    assert load_script("extract_messages").main([]) == 0  # no LLM key: routing reads with the rules


def test_extract_script_runs_the_job(no_dotenv, monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'collect.db'}")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("AGENT_MODEL", raising=False)
    script = load_script("extract_messages")
    seen = {}

    def fake_job(engine, annotate, **kwargs):
        seen.update(kwargs)
        from metro_malin.nlp.live import ExtractionRun
        return ExtractionRun(pending=2, failed=2)

    monkeypatch.setattr(script, "extract_pending", fake_job)
    assert script.main(["--budget", "5", "--since-hours", "2"]) == 1  # every attempt failed
    assert seen["budget"] == 5
    assert seen["now"] - seen["since"] == timedelta(hours=2)
    assert seen["now"].tzinfo == timezone.utc
    assert isinstance(seen["now"], datetime)

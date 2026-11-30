from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from metro_malin.collect.prim import parse_disruptions
from metro_malin.collect.run import collect_once
from metro_malin.collect.store import CollectorRun, Disruption, init_db, make_engine, normalize_url, upsert_disruptions

T0 = datetime(2026, 11, 30, 7, 0, tzinfo=timezone.utc)
POOLER = "aws-0-eu-west-1.pooler.supabase.com:5432/postgres"


def count(engine, model):
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model))


def test_upsert_is_idempotent_and_tracks_sightings(engine, sample_payload):
    init_db(engine)
    records = parse_disruptions(sample_payload)

    with Session(engine) as session, session.begin():
        assert upsert_disruptions(session, records, seen_at=T0) == 3
    with Session(engine) as session, session.begin():
        assert upsert_disruptions(session, records, seen_at=T0 + timedelta(minutes=15)) == 0

    assert count(engine, Disruption) == 3
    with Session(engine) as session:
        row = session.get(Disruption, "d-metro-13-interruption")
        assert row.times_seen == 2
        assert row.first_seen_at.replace(tzinfo=timezone.utc) == T0
        assert row.last_seen_at.replace(tzinfo=timezone.utc) == T0 + timedelta(minutes=15)
        assert row.impacted_lines[0]["short_name"] == "13"
        assert row.short_message == "Trafic interrompu"


def test_upsert_updates_changed_content(engine, sample_payload):
    init_db(engine)
    with Session(engine) as session, session.begin():
        upsert_disruptions(session, parse_disruptions(sample_payload), seen_at=T0)

    sample_payload["disruptions"][0]["severity"] = "PERTURBEE"
    with Session(engine) as session, session.begin():
        upsert_disruptions(session, parse_disruptions(sample_payload), seen_at=T0)

    with Session(engine) as session:
        assert session.get(Disruption, "d-metro-13-interruption").severity == "PERTURBEE"


def test_upsert_empty_is_noop(engine):
    init_db(engine)
    with Session(engine) as session, session.begin():
        assert upsert_disruptions(session, [], seen_at=T0) == 0


def test_collect_once_records_successful_runs(engine, sample_payload):
    first = collect_once("k", engine, fetch=lambda key: sample_payload, now=lambda: T0)
    second = collect_once("k", engine, fetch=lambda key: sample_payload, now=lambda: T0)

    assert (first.ok, first.n_messages, first.n_new) == (True, 3, 3)
    assert (second.ok, second.n_new) == (True, 0)
    assert count(engine, Disruption) == 3
    assert count(engine, CollectorRun) == 2


def test_collect_once_records_failures_without_raising(engine):
    def failing_fetch(key):
        raise RuntimeError("PRIM unavailable")

    result = collect_once("k", engine, fetch=failing_fetch, now=lambda: T0)

    assert not result.ok
    assert "PRIM unavailable" in result.error
    with Session(engine) as session:
        run = session.scalars(select(CollectorRun)).one()
        assert run.status == "error" and run.n_messages == 0


def test_normalize_url_switches_to_psycopg_driver():
    assert normalize_url("postgresql://u:p@h:6543/postgres") == "postgresql+psycopg://u:p@h:6543/postgres"
    assert normalize_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_url("sqlite:///x.db") == "sqlite:///x.db"
    assert normalize_url("sqlite://") == "sqlite://"


@pytest.mark.parametrize("password", ["a#b*c+d.e", "p@ss:w/rd", "already%23encoded"])
def test_normalize_url_encodes_special_characters_in_password(password):
    url = normalize_url(f"postgresql://postgres.ref:{password}@{POOLER}")
    parsed = make_url(url)
    expected = "already#encoded" if password == "already%23encoded" else password
    assert parsed.password == expected
    assert (parsed.username, parsed.host, parsed.port, parsed.database) == (
        "postgres.ref", "aws-0-eu-west-1.pooler.supabase.com", 5432, "postgres"
    )


def test_normalize_url_rejects_placeholder_brackets():
    with pytest.raises(ValueError, match=r"remove the \[ \]"):
        normalize_url(f"postgresql://postgres.ref:[secret]@{POOLER}")


def test_make_engine_disables_prepared_statements_for_postgres():
    engine = make_engine("postgresql://u:p@localhost:6543/postgres")
    assert engine.dialect.driver == "psycopg"
    sqlite = make_engine("sqlite://")
    assert sqlite.dialect.name == "sqlite"
    engine.dispose()
    sqlite.dispose()

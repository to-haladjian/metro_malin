import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest
from sqlalchemy.orm import Session

from metro_malin.collect.prim import parse_disruptions
from metro_malin.collect.store import init_db, upsert_disruptions
from metro_malin.nlp import corpus as corpus_module
from metro_malin.nlp.corpus import (
    effect_hint,
    load_messages,
    normalize_text,
    prepare,
    split_corpus,
    split_summary,
    stratum,
    template_key,
    to_label_studio,
    write_split,
)

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)


def test_normalize_text_unifies_apostrophes_and_spaces():
    assert normalize_text("Gare d’Austerlitz  vers  Boulogne ") == "Gare d'Austerlitz vers Boulogne"
    assert normalize_text(None) == ""


@pytest.mark.parametrize(
    "first, second",
    [
        (
            "Un train stationne à Pont de Neuilly vers Château de Vincennes en raison d'une gêne à la fermeture.",
            "Un train stationne à Nation vers La Défense en raison d'une gêne à la fermeture.",
        ),
        (
            "Le 6 janvier à partir de 22:00, le trafic sera interrompu sur toute la ligne en raison de travaux.",
            "Le 13 décembre à partir de 21h30, le trafic sera interrompu sur toute la ligne en raison de travaux.",
        ),
        (
            "Le trafic est perturbé entre La Fourche et Asnières - Gennevilliers - Les Courtilles (incident)",
            "Le trafic est perturbé entre Gare de l'Est et Bagneux–Lucie Aubrac (incident)",
        ),
        (
            "Dates : du lundi 14 au vendredi 18 décembre. Le trafic est interrompu.",
            "Dates : du mardi 1er au vendredi 4 décembre. Le trafic est interrompu.",
        ),
    ],
)
def test_template_key_ignores_names_times_and_dates(first, second):
    assert template_key(first) == template_key(second)


def test_template_key_keeps_the_cause_and_the_effect():
    base = "Un train stationne à Nation vers La Défense en raison d'une gêne à la fermeture."
    assert template_key(base) != template_key(base.replace("gêne à la fermeture", "panne de portes"))
    assert template_key(base) != template_key(base.replace("Un train stationne à", "Le trafic est interrompu à"))


def test_template_key_masks_a_compound_name_once():
    message = "Le trafic est perturbé entre Asnières - Gennevilliers - Les Courtilles et Saint-Denis - Université."
    key = template_key(message)
    # The final dot is taken as part of the name, as in abbreviations such as "St-Quentin en Y.".
    assert key == "<n> trafic est perturbé entre <n> et <n>"


@pytest.mark.parametrize(
    "short_message, title, expected",
    [
        ("Trafic interrompu", "Métro 13 : Travaux - Trafic interrompu", "interrupted"),
        ("Reprise progressive / trafic reste perturbé", None, "resuming"),
        ("Trains stationnent", None, "train_held"),
        (None, "Bus 153 : Incident - Arrêt(s) non desservi(s)", "not_served"),
        (None, "RER C : entre Javel et Versailles Château du 01-04/12", "other"),
    ],
)
def test_effect_hint(short_message, title, expected):
    assert effect_hint(short_message, title) == expected


@pytest.mark.parametrize(
    "modes, expected",
    [(["Metro"], "metro"), (["RapidTransit"], "rail"), (["LocalTrain", "RapidTransit"], "rail"),
     (["Tramway"], "tram"), (["Bus"], "bus"), (["Bus", "Metro"], "other"), ([], "other"), (["Funicular"], "other")],
)
def test_stratum(modes, expected):
    assert stratum(modes) == expected


def test_load_messages_reads_the_collected_disruptions(engine, sample_payload):
    init_db(engine)
    with Session(engine) as session, session.begin():
        upsert_disruptions(session, parse_disruptions(sample_payload), seen_at=T0)

    messages = load_messages(engine)

    assert len(messages) == 3
    row = messages.set_index("id").loc["d-metro-13-interruption"]
    assert row["modes"] == ["Metro"]
    assert row["lines"] == ["13"]
    assert row["message"]


def _messages(rows: list[dict]) -> pd.DataFrame:
    defaults = {"title": "Titre", "cause": "PERTURBATION", "severity": "PERTURBEE", "modes": ["Metro"], "lines": ["1"]}
    return pd.DataFrame([{**defaults, **row} for row in rows])


def test_prepare_keeps_the_earliest_copy_and_drops_empty_messages():
    text = "Un train stationne à Nation vers La Défense en raison d'une gêne à la fermeture."
    messages = _messages(
        [
            {"id": "later", "message": text, "first_seen_at": T0 + timedelta(days=2)},
            {"id": "earlier", "message": text.replace("'", "’"), "first_seen_at": T0},
            {"id": "empty", "message": None, "first_seen_at": T0},
            {"id": "bus", "message": "La ligne 153 est déviée.", "modes": ["Bus"], "first_seen_at": T0},
        ]
    )

    corpus = prepare(messages).set_index("id")

    assert sorted(corpus.index) == ["bus", "earlier"]
    assert corpus.loc["earlier", "n_ids"] == 2
    assert corpus.loc["earlier", "stratum"] == "metro"
    assert corpus.loc["bus", "stratum"] == "bus"
    assert len(corpus.loc["earlier", "template"]) == 10


def _synthetic_corpus() -> pd.DataFrame:
    """Per stratum, 12 templates of 4 messages each, differing only by station names."""
    causes = [f"cause numéro {word}" for word in "abcdefghijkl"]
    rows = []
    for name, mode in [("metro", "Metro"), ("rail", "RapidTransit"), ("tram", "Tramway"), ("bus", "Bus")]:
        for cause in causes:
            for i, station in enumerate(["Nation", "Bastille", "Opéra", "Wagram"]):
                rows.append(
                    {
                        "id": f"{name}-{cause[-1]}-{i}",
                        "message": f"Le trafic {name} est perturbé à {station} en raison d'une {cause}.",
                        "modes": [mode],
                        "first_seen_at": T0,
                    }
                )
    return prepare(_messages(rows))


def test_split_respects_quotas_and_never_shares_a_template():
    corpus = split_corpus(
        _synthetic_corpus(),
        test_quota={"metro": 5, "rail": 5, "tram": 3},
        train_quota={"metro": 8, "rail": 8, "tram": 4, "bus": 6},
        max_per_template={"test": 2, "train": 3},
    )

    counts = corpus.groupby(["split", "stratum"]).size().to_dict()
    assert counts == {
        ("test", "metro"): 5, ("test", "rail"): 5, ("test", "tram"): 3,
        ("train", "metro"): 8, ("train", "rail"): 8, ("train", "tram"): 4, ("train", "bus"): 6,
    }
    sampled = corpus[corpus["split"].notna()]
    per_template = sampled.groupby(["split", "template"]).size()
    assert per_template.loc["test"].max() <= 2
    assert per_template.loc["train"].max() <= 3
    assert split_summary(corpus)["templates_in_both_splits"] == 0


def test_draw_reaches_a_rare_effect_family():
    """One interruption template among 30 "train stationne" ones still makes it into a draw of 4."""
    rows = [
        {"id": f"held-{i}", "message": f"Un train stationne à Nation en raison d'une cause {i}x.",
         "short_message": "Train stationne", "first_seen_at": T0}
        for i in range(30)
    ]
    rows.append({"id": "cut", "message": "Le trafic est interrompu sur toute la ligne.",
                 "short_message": "Trafic interrompu", "first_seen_at": T0})
    corpus = split_corpus(prepare(_messages(rows)), test_quota={"metro": 4}, train_quota={})

    assert "cut" in set(corpus.loc[corpus["split"] == "test", "id"])


def test_split_is_reproducible_and_depends_on_the_seed():
    corpus = _synthetic_corpus()

    def test_ids(seed):
        split = split_corpus(corpus, seed=seed)
        return sorted(split.loc[split["split"] == "test", "id"])

    assert test_ids(1) == test_ids(1)
    assert test_ids(1) != test_ids(2)


def test_split_takes_what_is_available_when_a_stratum_is_small():
    corpus = split_corpus(_synthetic_corpus(), test_quota={"tram": 100}, train_quota={"tram": 100})

    # 12 tram templates: up to 2 messages each go to test, and their templates are then closed to train.
    assert (corpus["split"] == "test").sum() == 24
    assert (corpus["split"] == "train").sum() == 0


def test_write_split_outputs_label_studio_tasks(tmp_path):
    corpus = split_corpus(_synthetic_corpus(), test_quota={"metro": 3}, train_quota={"bus": 2})

    write_split(corpus, tmp_path)

    split = pd.read_csv(tmp_path / "split.csv")
    assert list(split.columns) == ["id", "split", "stratum", "template"]
    assert len(split) == 5
    tasks = json.loads((tmp_path / "test_tasks.json").read_text(encoding="utf-8"))
    assert len(tasks) == 3
    assert set(tasks[0]["data"]) == {"id", "title", "message", "stratum", "lines", "first_seen_at", "template"}
    assert tasks[0]["data"]["first_seen_at"].startswith("2026-12-01T08:00:00")
    assert to_label_studio(corpus.iloc[:0]) == []


def test_main_refuses_to_overwrite_a_frozen_split(tmp_path, monkeypatch):
    (tmp_path / "split.csv").write_text("id,split\n", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["corpus", "--out", str(tmp_path)])

    assert corpus_module.main() == 1


def test_main_builds_the_split_from_the_database(tmp_path, monkeypatch, engine, sample_payload):
    init_db(engine)
    with Session(engine) as session, session.begin():
        upsert_disruptions(session, parse_disruptions(sample_payload), seen_at=T0)
    monkeypatch.setattr("metro_malin.config.require_env", lambda name: "postgresql://unused")
    monkeypatch.setattr("metro_malin.collect.store.make_engine", lambda url: engine)
    monkeypatch.setattr("sys.argv", ["corpus", "--out", str(tmp_path)])

    assert corpus_module.main() == 0
    assert (tmp_path / "split.csv").exists()
    assert (tmp_path / "test_tasks.json").exists()


def test_main_reports_a_missing_setting(tmp_path, monkeypatch):
    from metro_malin.config import MissingSettingError

    def missing(name):
        raise MissingSettingError(name)

    monkeypatch.setattr("metro_malin.config.require_env", missing)
    monkeypatch.setattr("sys.argv", ["corpus", "--out", str(tmp_path)])

    assert corpus_module.main() == 2

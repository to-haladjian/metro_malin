"""Rules approach on the guide's examples, assembly into impacts, and the evaluation harness."""

import json

import pytest

from metro_malin.nlp import evaluate as evaluate_module
from metro_malin.nlp.assemble import impacts
from metro_malin.nlp.evaluate import (
    anchors_without_effect,
    evaluate_approach,
    impact_keys,
    load_gold,
    per_message,
    prf,
    span_keys,
)
from metro_malin.nlp.label_studio import to_prediction
from metro_malin.nlp.rules import extract
from metro_malin.nlp.schema import Annotation, Span


def spans(message):
    return [(s.label, s.text, s.effect) for s in extract(message).spans]


@pytest.mark.parametrize(
    "message, expected",
    [
        ("Le trafic est perturbé entre La Fourche et Asnières - Gennevilliers - Les Courtilles en raison d'un "
         "incident d'exploitation à Asnières - Gennevilliers - Les Courtilles .",
         [("FROM", "La Fourche", "disrupted"), ("TO", "Asnières - Gennevilliers - Les Courtilles", None),
          ("INCIDENT_AT", "Asnières - Gennevilliers - Les Courtilles", None)]),
        ("Un train stationne à Pont de Neuilly vers Château de Vincennes en raison d'une gêne à la fermeture "
         "des portes d'un train .",
         [("STATION", "Pont de Neuilly", "train_held"), ("DIRECTION", "Château de Vincennes", None)]),
        ("Le trafic est interrompu entre Javel et Versailles Château / St-Quentin en Yvelines : - Dernier départ",
         [("FROM", "Javel", "interrupted"), ("TO", "Versailles Château", None),
          ("TO", "St-Quentin en Yvelines", None)]),
        ("Jusqu'au 23 avril 2027 inclus, l'arrêt n'est pas desservi à République en raison de travaux de rénovation",
         [("END_DATE", "23 avril 2027", None), ("STATION", "République", "not_served")]),
        ("Le 3 décembre à partir de 08:30, les accès à la station Champs-Elysées – Clémenceau seront fermés, les "
         "trains ne marqueront pas l'arrêt en raison de mesures de sécurité",
         [("START_DATE", "3 décembre", None), ("START_TIME", "08:30", None),
          ("STATION", "Champs-Elysées – Clémenceau", "not_served")]),
    ],
)
def test_rules_on_the_guide_examples(message, expected):
    assert spans(message) == expected


def test_rules_whole_line_replacement_bus_and_choices():
    annotation = extract("Période : les soirées. Dates : du mardi 1er au vendredi 18 décembre (sauf samedi, dimanche "
                         "et fête). Le trafic est interrompu sur toute la ligne. Bus de remplacement entre Les "
                         "Courtilles et Porte de Clichy. Motif : travaux sur le réseau ferré.")

    assert [(s.label, s.text) for s in annotation.spans] == [
        ("START_DATE", "1er"), ("END_DATE", "18 décembre"), ("WHOLE_LINE", "sur toute la ligne"),
        ("BUS_FROM", "Les Courtilles"), ("BUS_TO", "Porte de Clichy")]
    assert (annotation.cause, annotation.days, annotation.part_of_day) == ("works", "weekdays", "evening")
    assert set(annotation.flags) == {"except_holidays", "replacement_bus"}


def test_rules_nearest_verb_for_lines_strongest_for_stations():
    annotation = extract("La gare de Vincennes en direction de Saint-Germain-en-Laye n'est pas desservie et le "
                         "trafic est perturbé sur le reste de la ligne.")
    assert [(s.label, s.effect) for s in annotation.spans if s.effect] == [("STATION", "not_served"),
                                                                          ("WHOLE_LINE", "disrupted")]


def test_rules_on_a_message_without_impact():
    annotation = extract("Risque de forte affluence à bord des trains suivants. Motif : train immobilisé aux ateliers.")
    assert annotation.spans == [] and annotation.flags == ["crowding_warning"] and annotation.cause == "technical"


def test_assembly_rules():
    annotation = Annotation(spans=[
        Span(label="FROM", text="Javel", effect="interrupted"), Span(label="TO", text="Versailles Château"),
        Span(label="TO", text="St-Quentin"), Span(label="VIA", text="Viroflay"),
        Span(label="DIRECTION", text="Javel"), Span(label="WHOLE_LINE", text="sur le reste", effect="disrupted"),
        Span(label="STATION", text="Cité", effect="not_served"), Span(label="TO", text="orphan, no impact before"),
    ])

    result = impacts(annotation)

    assert [(i.effect, i.scope, i.start, i.end, i.station) for i in result] == [
        ("interrupted", "segment", "Javel", "Versailles Château", None),
        ("interrupted", "segment", "Javel", "St-Quentin", None),
        ("disrupted", "whole_line", None, None, None),
        ("not_served", "station", None, None, "Cité"),
        ("interrupted", "segment", "Javel", "orphan, no impact before", None),
    ]
    assert result[1].via == ["Viroflay"] and result[1].direction == "Javel"
    assert impacts(Annotation(spans=[Span(label="TO", text="alone")])) == []


def test_keys_normalise_names_and_matching_counts():
    gold = Annotation(spans=[Span(label="STATION", text="Saint-Michel", effect="not_served")], cause="works")
    predicted = Annotation(spans=[Span(label="STATION", text="St Michel", effect="slowed")], cause="technical")

    assert span_keys(gold) == span_keys(predicted)
    assert impact_keys(gold) != impact_keys(predicted)
    assert impact_keys(gold, with_effect=False) == impact_keys(predicted, with_effect=False)
    row = per_message(gold, predicted)
    assert row["spans"] == (1, 1, 1) and row["impacts"] == (0, 1, 1) and row["placement"] == (1, 1, 1)
    assert row["cause"] == 0.0 and row["days"] == 1.0
    assert prf(0, 0, 0)["f1"] == 1.0  # nothing to find, nothing found
    assert prf(0, 2, 0)["precision"] == 0.0 and prf(0, 0, 2)["recall"] == 0.0


MESSAGES = {
    "m1": "Le trafic est interrompu entre Javel et Pont de Sèvres en raison de travaux.",
    "m2": "L'arrêt n'est pas desservi à République en raison d'un malaise voyageur.",
}


@pytest.fixture
def gold_file(tmp_path):
    gold = {
        "m1": Annotation(spans=[Span(label="FROM", text="Javel", effect="interrupted"),
                                Span(label="TO", text="Pont de Sèvres")], cause="works"),
        "m2": Annotation(spans=[Span(label="STATION", text="République", effect="not_served")], cause="passenger"),
    }
    export = []
    for task_id, annotation in gold.items():
        prediction, _ = to_prediction(annotation, MESSAGES[task_id], "gold")
        export.append({"data": {"id": task_id, "title": "Métro", "message": MESSAGES[task_id]},
                       "annotations": [{"result": prediction["result"]}]})
    export.append({"data": {"id": "m3", "title": "x", "message": "pas annoté"}, "annotations": []})
    path = tmp_path / "test_annotated.json"
    path.write_text(json.dumps(export, ensure_ascii=False))
    return path


def test_load_gold_skips_unannotated_tasks(gold_file):
    gold = load_gold(gold_file)
    assert [g["id"] for g in gold] == ["m1", "m2"]
    assert gold[1]["annotation"].spans[0].effect == "not_served"


def test_rules_score_perfectly_on_these_formulaic_messages(gold_file):
    report = evaluate_approach(load_gold(gold_file), lambda item: extract(item["message"]))

    assert report["spans"]["f1"] == 1.0 and report["impacts"]["f1"] == 1.0
    assert report["cause_accuracy"] == 1.0 and report["messages"] == 2 and report["failed"] == 0
    assert report["per_label"]["STATION"]["f1"] == 1.0
    low, high = report["ci95"]["spans_f1"]
    assert low <= high <= 1.0


def test_a_failing_approach_counts_as_empty(gold_file):
    def broken(item):
        raise RuntimeError("model down")

    report = evaluate_approach(load_gold(gold_file), broken)
    assert report["failed"] == 2 and report["spans"]["recall"] == 0.0


def test_main_with_rules_and_camembert_file(gold_file, tmp_path, monkeypatch):
    predictions = tmp_path / "camembert.json"
    predictions.write_text(json.dumps([{"id": "m1", "annotation": {"spans": [], "cause": "works"}}]))
    out = tmp_path / "report.json"
    monkeypatch.setattr("sys.argv", ["evaluate", "--gold", str(gold_file), "--approaches", "rules", "camembert",
                                     "--camembert", str(predictions), "--out", str(out)])

    assert evaluate_module.main() == 0
    report = json.loads(out.read_text())
    assert set(report["approaches"]) == {"rules", "camembert"}
    assert report["approaches"]["camembert"]["failed"] == 1  # m2 has no prediction

    monkeypatch.setattr("sys.argv", ["evaluate", "--gold", str(tmp_path / "missing.json")])
    assert evaluate_module.main() == 1
    monkeypatch.setattr("sys.argv", ["evaluate", "--gold", str(gold_file), "--approaches", "camembert"])
    assert evaluate_module.main() == 2


def test_anchors_without_effect_are_reported(gold_file, tmp_path, monkeypatch):
    items = load_gold(gold_file)
    assert anchors_without_effect(items) == []

    export = json.loads(gold_file.read_text())
    export[0]["annotations"][0]["result"] = [r for r in export[0]["annotations"][0]["result"]
                                             if r["from_name"] != "effect"]
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps(export, ensure_ascii=False))
    assert anchors_without_effect(load_gold(broken)) == [("m1", "FROM", "Javel")]

    monkeypatch.setattr("sys.argv", ["evaluate", "--gold", str(broken), "--approaches", "rules",
                                     "--out", str(tmp_path / "r.json")])
    assert evaluate_module.main() == 3

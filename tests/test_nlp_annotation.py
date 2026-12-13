"""Annotation format, Label Studio conversions, LLM annotator and pre-annotation (offline)."""

import json

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from metro_malin.nlp import preannotate as preannotate_module
from metro_malin.nlp.label_studio import from_result, locate, to_prediction
from metro_malin.nlp.llm import GUIDE, annotate, build_annotator, guide_rules, message_prompt
from metro_malin.nlp.preannotate import completed, preannotate
from metro_malin.nlp.schema import Annotation, Span

MESSAGE = ("Le trafic est perturbé entre La Fourche et Asnières - Gennevilliers - Les Courtilles en raison d'un "
           "incident d'exploitation à Asnières - Gennevilliers - Les Courtilles .")
ANNOTATION = Annotation(
    spans=[Span(label="FROM", text="La Fourche", effect="disrupted"),
           Span(label="TO", text="Asnières - Gennevilliers - Les Courtilles"),
           Span(label="INCIDENT_AT", text="Asnières - Gennevilliers - Les Courtilles")],
    cause="operations",
)


def test_locate_finds_repeated_names_in_reading_order():
    located, missing = locate(MESSAGE, ANNOTATION.spans)

    assert missing == []
    assert [s.label for s in located] == ["FROM", "TO", "INCIDENT_AT"]
    assert MESSAGE[located[1].start:located[1].end] == "Asnières - Gennevilliers - Les Courtilles"
    assert located[2].start > located[1].end  # the second mention, not the first again
    assert located[0].effect == "disrupted" and located[1].effect is None


def test_locate_reports_excerpts_not_in_the_message():
    located, missing = locate(MESSAGE, [Span(label="STATION", text="Châtelet", effect="not_served"),
                                        Span(label="FROM", text="La Fourche", effect="disrupted")])
    assert [s.text for s in missing] == ["Châtelet"]
    assert [s.text for s in located] == ["La Fourche"]


def test_locate_drops_effects_on_non_anchors():
    located, _ = locate(MESSAGE, [Span(label="TO", text="La Fourche", effect="interrupted")])
    assert located[0].effect is None


def test_prediction_round_trips_through_label_studio():
    prediction, missing = to_prediction(ANNOTATION.model_copy(update={"flags": ["replacement_bus"]}), MESSAGE, "m")

    assert missing == [] and prediction["model_version"] == "m"
    result = prediction["result"]
    region = next(item for item in result if item["type"] == "labels" and item["value"]["labels"] == ["FROM"])
    effect = next(item for item in result if item["from_name"] == "effect")
    assert effect["id"] == region["id"] and effect["value"]["choices"] == ["disrupted"]

    annotation, located = from_result(result)
    assert annotation.spans == [Span(label="FROM", text="La Fourche", effect="disrupted"),
                                Span(label="TO", text="Asnières - Gennevilliers - Les Courtilles"),
                                Span(label="INCIDENT_AT", text="Asnières - Gennevilliers - Les Courtilles")]
    assert (annotation.cause, annotation.days, annotation.flags) == ("operations", "unspecified", ["replacement_bus"])
    assert len(located) == 3


def test_from_result_with_missing_choices_keeps_defaults():
    annotation, located = from_result([])
    assert annotation == Annotation() and located == []


def test_guide_rules_cover_categories_segments_and_hard_cases():
    rules = guide_rules(GUIDE)
    assert rules.startswith("## 3. Catégories")
    assert "## 4. Segments de texte" in rules and "## 6. Cas difficiles" in rules
    assert "## 7. Constitution" not in rules  # the corpus section is not for the model
    assert "Titre" in message_prompt("Métro 13", MESSAGE)


def scripted(*answers):
    """Each answer is the Annotation dict the fake model returns on that request."""
    def respond(messages, info: AgentInfo) -> ModelResponse:
        turn = sum(isinstance(m, ModelResponse) for m in messages)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, answers[turn])])
    return FunctionModel(respond)


def test_annotator_asks_again_when_an_anchor_has_no_effect():
    bare = {"spans": [{"label": "STATION", "text": "Chamfleury"}], "cause": "operations"}
    fixed = {"spans": [{"label": "STATION", "text": "Chamfleury", "effect": "reduced_service"}], "cause": "operations"}

    annotation = annotate(build_annotator(scripted(bare, fixed), guide="rules"), "Bus 5140", "Chamfleury : 17:58")

    assert annotation.spans[0].effect == "reduced_service"


def test_preannotate_saves_each_task_and_resumes(tmp_path):
    tasks = [{"data": {"id": f"t{i}", "title": "Métro 13", "message": MESSAGE}} for i in range(3)]
    answer = ANNOTATION.model_dump()
    saved = []

    counts = preannotate(build_annotator(scripted(answer, answer, answer), guide="rules"), tasks, {}, "m",
                         saved.append)

    assert counts == {"tasks": 3, "already_done": 0, "annotated": 3, "failed": 0, "spans": 9, "spans_not_found": 0}
    assert len(saved) == 4 and all("predictions" in t for t in saved[-1])  # one per task, then the final save

    out = tmp_path / "pre.json"
    out.write_text(json.dumps(saved[0]))  # interrupted after the first task
    done = completed(out)
    assert list(done) == ["t0"]

    def fail(messages, info):
        raise RuntimeError("quota")

    counts = preannotate(build_annotator(FunctionModel(fail), guide="rules"), tasks, done, "m", lambda _: None)
    assert counts["already_done"] == 1 and counts["failed"] == 2

    # Resuming with the middle task missing: no suggestion already obtained may be lost on save.
    done = {t["data"]["id"]: t for t in saved[-1] if t["data"]["id"] != "t1"}
    resaved = []
    preannotate(build_annotator(scripted(answer), guide="rules"), tasks, done, "m", resaved.append)
    assert all("predictions" in t for t in resaved[0]) and all("predictions" in t for t in resaved[-1])
    assert completed(tmp_path / "missing.json") == {}


def test_main_refuses_the_test_tasks(tmp_path, monkeypatch):
    test_tasks = tmp_path / "test_tasks.json"
    test_tasks.write_text("[]")
    monkeypatch.setattr("sys.argv", ["preannotate", "--tasks", str(test_tasks), "--out", str(tmp_path / "o.json")])
    assert preannotate_module.main() == 2


def test_main_runs_on_training_tasks(tmp_path, monkeypatch):
    tasks = tmp_path / "train_tasks.json"
    tasks.write_text(json.dumps([{"data": {"id": "t0", "title": "x", "message": MESSAGE}}]))
    out = tmp_path / "out.json"
    model = scripted(ANNOTATION.model_dump())
    monkeypatch.setattr("metro_malin.agent.models.agent_model", lambda spec=None: model)
    monkeypatch.setattr("sys.argv", ["preannotate", "--tasks", str(tasks), "--out", str(out)])

    assert preannotate_module.main() == 0
    assert json.loads(out.read_text())[0]["predictions"][0]["result"]


@pytest.mark.parametrize("label", ["WHOLE_LINE", "FROM", "STATION"])
def test_anchor_labels_keep_their_effect(label):
    located, _ = locate("x " + MESSAGE, [Span(label=label, text="La Fourche", effect="slowed")])
    assert located[0].effect == "slowed"

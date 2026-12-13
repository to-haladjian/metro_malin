"""CamemBERT approach without a GPU: BIO tags from token offsets, decoding, effect and choice classifiers."""

import re

from metro_malin.nlp.camembert import TAGS, ChoiceModels, anchor_context, bio_tags, decode
from metro_malin.nlp.label_studio import locate
from metro_malin.nlp.schema import Annotation, Span

MESSAGE = "Le trafic est interrompu entre La Fourche et Porte de Clichy en raison de travaux."


def word_offsets(text: str) -> list[tuple[int, int]]:
    """Stands in for a tokenizer: one token per word, plus special tokens at both ends."""
    return [(0, 0)] + [m.span() for m in re.finditer(r"\w+", text)] + [(0, 0)]


def located(message, spans):
    return locate(message, spans)[0]


def test_tags_follow_the_segments():
    spans = located(MESSAGE, [Span(label="FROM", text="La Fourche", effect="interrupted"),
                              Span(label="TO", text="Porte de Clichy")])
    tags = bio_tags(word_offsets(MESSAGE), spans)

    words = ["[CLS]"] + re.findall(r"\w+", MESSAGE) + ["[SEP]"]
    tagged = {w: t for w, t in zip(words, tags) if t != "O"}
    assert tagged == {"La": "B-FROM", "Fourche": "I-FROM", "Porte": "B-TO", "de": "I-TO", "Clichy": "I-TO"}
    assert tags[0] == "O" and tags[-1] == "O"
    assert set(tags) <= set(TAGS)


def test_decode_reverses_the_tags():
    spans = located(MESSAGE, [Span(label="FROM", text="La Fourche", effect="interrupted"),
                              Span(label="TO", text="Porte de Clichy")])
    offsets = word_offsets(MESSAGE)

    decoded = decode(MESSAGE, offsets, bio_tags(offsets, spans))

    assert [(s.label, s.text) for s in decoded] == [("FROM", "La Fourche"), ("TO", "Porte de Clichy")]
    assert MESSAGE[decoded[1].start:decoded[1].end] == "Porte de Clichy"


def test_decode_starts_a_segment_on_a_lone_inside_tag_or_a_label_change():
    offsets = word_offsets("Nation et Bastille")
    assert [(s.label, s.text) for s in decode("Nation et Bastille", offsets,
                                               ["O", "I-STATION", "O", "B-STATION", "O"])] == [
        ("STATION", "Nation"), ("STATION", "Bastille")]
    assert [s.label for s in decode("Nation Bastille", word_offsets("Nation Bastille"),
                                    ["O", "B-FROM", "I-TO", "O"])] == ["FROM", "TO"]


def test_anchor_context_marks_the_anchor():
    span = located(MESSAGE, [Span(label="FROM", text="La Fourche", effect="interrupted")])[0]
    context = anchor_context(MESSAGE, span)
    assert context.startswith("FROM ") and "interrompu entre [ANCRE] et Porte" in context


def examples():
    rows = [
        ("Le trafic est interrompu entre A et B en raison de travaux.", "interrupted", "works", ["replacement_bus"]),
        ("Le trafic est interrompu entre C et D en raison de travaux de nuit.", "interrupted", "works",
         ["replacement_bus"]),
        ("Le trafic est perturbé entre E et F en raison d'un malaise voyageur.", "disrupted", "passenger", []),
        ("Le trafic est perturbé entre G et H suite à un malaise voyageur.", "disrupted", "passenger", []),
    ]
    out = []
    for message, effect, cause, flags in rows:
        letters = re.findall(r"entre (\w) et (\w)", message)[0]
        annotation = Annotation(spans=[Span(label="FROM", text=letters[0], effect=effect),
                                       Span(label="TO", text=letters[1])], cause=cause, flags=flags)
        out.append((message, annotation, located(message, annotation.spans)))
    return out


def test_choice_models_learn_effects_causes_and_flags():
    models = ChoiceModels().fit(examples())
    message = "Le trafic est interrompu entre X et Y en raison de travaux."

    predicted = models.predict(message, located(message, [Span(label="FROM", text="X"), Span(label="TO", text="Y")]))

    assert predicted.spans[0].effect == "interrupted" and predicted.spans[1].effect is None
    assert predicted.cause == "works"
    assert predicted.flags == ["replacement_bus"]
    assert predicted.days == "unspecified"  # a single value in training: constant fallback


def test_choice_models_without_any_anchor():
    models = ChoiceModels().fit([("Information voyageurs.", Annotation(), [])])
    assert models.predict("Autre message.", []) == Annotation()

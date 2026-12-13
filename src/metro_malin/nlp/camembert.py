"""CamemBERT approach, the parts that do not need a GPU (the training itself runs in
`notebooks/camembert_extraction.ipynb` on a free Kaggle or Colab GPU).

The approach has three pieces:
- **segments**: CamemBERT fine-tuned for token classification with BIO tags (B-FROM, I-FROM, ...).
  `bio_tags` turns annotated segments into one tag per token (using the tokenizer's character
  offsets); `decode` turns predicted tags back into segments;
- **effect of each anchor**: a small classifier (TF-IDF + logistic regression) on the words around
  the anchor, since 8 effects x 3 anchor labels would be too many tags for 140 messages;
- **message-level choices** (cause, days, part of day, flags): the same kind of classifier on the
  whole message.

`predict` assembles them into the common `Annotation`, so the evaluation treats this approach
exactly like the rules and the LLM.
"""

from collections.abc import Sequence

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline, make_pipeline

from metro_malin.nlp.schema import ANCHORS, Annotation, LocatedSpan, Span, SpanLabel

SPAN_LABELS: tuple[str, ...] = SpanLabel.__args__
TAGS: list[str] = ["O"] + [f"{prefix}-{label}" for label in SPAN_LABELS for prefix in ("B", "I")]
CONTEXT_CHARS = 60


def bio_tags(offsets: Sequence[tuple[int, int]], spans: Sequence[LocatedSpan]) -> list[str]:
    """One tag per token. Special tokens (offset (0, 0)) get "O"; the notebook masks them in the loss."""
    tags = []
    for start, end in offsets:
        tag = "O"
        if end > start:
            for span in spans:
                if start < span.end and span.start < end:
                    tag = ("B-" if start <= span.start else "I-") + span.label
                    break
        tags.append(tag)
    return tags


def decode(message: str, offsets: Sequence[tuple[int, int]], tags: Sequence[str]) -> list[LocatedSpan]:
    """Runs of B-/I- tags of one label back to segments (an I- without a B- starts a segment too)."""
    spans: list[LocatedSpan] = []
    current: dict | None = None
    for (start, end), tag in zip(offsets, tags):
        if end <= start or tag == "O":
            current = None
            continue
        prefix, label = tag.split("-", 1)
        if prefix == "B" or current is None or current["label"] != label:
            current = {"label": label, "start": start, "end": end}
            spans.append(current)
        else:
            current["end"] = end
    out = []
    for span in spans:
        text = message[span["start"]:span["end"]].strip(" .,;:")
        if text:
            first = message.index(text, span["start"])
            out.append(LocatedSpan(label=span["label"], start=first, end=first + len(text), text=text))
    return out


def anchor_context(message: str, span: LocatedSpan) -> str:
    """The anchor's label and the words around it: what its effect is read from."""
    left = message[max(0, span.start - CONTEXT_CHARS):span.start]
    right = message[span.end:span.end + CONTEXT_CHARS]
    return f"{span.label} {left.strip()} [ANCRE] {right.strip()}"


def _classifier() -> Pipeline:
    return make_pipeline(TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, min_df=1),
                         LogisticRegression(max_iter=2000, class_weight="balanced"))


class _Constant:
    """Fallback when a field has a single value in the training data."""

    def __init__(self, value: str):
        self.value = value

    def predict(self, texts):
        return [self.value] * len(texts)


def _fit(texts: list[str], labels: list[str]):
    if len(set(labels)) < 2:
        return _Constant(labels[0] if labels else "unspecified")
    return _classifier().fit(texts, labels)


class ChoiceModels:
    """Effect of each anchor, and the message-level choices, learnt from annotated messages."""

    def fit(self, examples: Sequence[tuple[str, Annotation, Sequence[LocatedSpan]]]) -> "ChoiceModels":
        contexts, effects = [], []
        for message, _, located in examples:
            for span in located:
                if span.label in ANCHORS and span.effect:
                    contexts.append(anchor_context(message, span))
                    effects.append(span.effect)
        self.effect = _fit(contexts, effects)
        messages = [message for message, _, _ in examples]
        self.choices = {field: _fit(messages, [getattr(a, field) for _, a, _ in examples])
                        for field in ("cause", "days", "part_of_day")}
        flags = sorted({flag for _, a, _ in examples for flag in a.flags})
        self.flags = {flag: _fit(messages, [str(flag in a.flags) for _, a, _ in examples]) for flag in flags}
        return self

    def predict(self, message: str, located: Sequence[LocatedSpan]) -> Annotation:
        spans = []
        for span in located:
            effect = self.effect.predict([anchor_context(message, span)])[0] if span.label in ANCHORS else None
            spans.append(Span(label=span.label, text=span.text, effect=effect))
        choices = {field: model.predict([message])[0] for field, model in self.choices.items()}
        flags = [flag for flag, model in self.flags.items() if model.predict([message])[0] == "True"]
        return Annotation(spans=spans, flags=flags, **choices)

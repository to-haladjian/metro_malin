"""Between annotations and Label Studio (the configuration of appendix A of the annotation guide).

- `locate`: finds each excerpt in the message, in reading order, to get its character offsets;
  an excerpt that is not in the message is reported, never invented.
- `to_prediction`: an annotation as a Label Studio pre-annotation, shown to the annotator as a
  suggestion to correct.
- `from_result`: the result of a Label Studio annotation (export) back to an `Annotation`.
"""

import uuid

from metro_malin.nlp.schema import ANCHORS, Annotation, LocatedSpan, Span

TO_NAME = "message"
CHOICE_FIELDS = ("cause", "days", "part_of_day")


def locate(message: str, spans: list[Span]) -> tuple[list[LocatedSpan], list[Span]]:
    """(located spans, spans not found). Each excerpt is looked for after the previous one, so a
    station named twice ("à Asnières ... à Asnières") gets the right occurrence; failing that, from
    the start of the message."""
    located, missing = [], []
    cursor = 0
    for span in spans:
        text = span.text.strip()
        start = message.find(text, cursor) if text else -1
        if start < 0 and text:
            start = message.find(text)
        if start < 0:
            missing.append(span)
            continue
        end = start + len(text)
        located.append(LocatedSpan(label=span.label, start=start, end=end, text=text,
                                   effect=span.effect if span.label in ANCHORS else None))
        cursor = end
    return located, missing


def to_result(annotation: Annotation, located: list[LocatedSpan]) -> list[dict]:
    """Label Studio result items: one per segment, its effect as a per-region choice sharing the
    region id, then the message-level choices."""
    items = []
    for span in located:
        region = uuid.uuid4().hex[:10]
        value = {"start": span.start, "end": span.end, "text": span.text}
        items.append({"id": region, "from_name": "span", "to_name": TO_NAME, "type": "labels",
                      "value": {**value, "labels": [span.label]}})
        if span.effect:
            items.append({"id": region, "from_name": "effect", "to_name": TO_NAME, "type": "choices",
                          "value": {**value, "choices": [span.effect]}})
    for field in CHOICE_FIELDS:
        items.append({"id": uuid.uuid4().hex[:10], "from_name": field, "to_name": TO_NAME, "type": "choices",
                      "value": {"choices": [getattr(annotation, field)]}})
    if annotation.flags:
        items.append({"id": uuid.uuid4().hex[:10], "from_name": "flags", "to_name": TO_NAME, "type": "choices",
                      "value": {"choices": list(annotation.flags)}})
    return items


def to_prediction(annotation: Annotation, message: str, model_version: str) -> tuple[dict, list[Span]]:
    located, missing = locate(message, annotation.spans)
    return {"model_version": model_version, "result": to_result(annotation, located)}, missing


def from_result(result: list[dict]) -> tuple[Annotation, list[LocatedSpan]]:
    """An exported Label Studio result back to an annotation, spans sorted in reading order."""
    regions: dict[str, dict] = {}
    choices: dict[str, list[str]] = {}
    for item in result:
        value = item.get("value", {})
        if item.get("type") == "labels":
            regions.setdefault(item["id"], {}).update(label=value["labels"][0], start=value["start"],
                                                      end=value["end"], text=value["text"])
        elif item.get("from_name") == "effect":
            regions.setdefault(item["id"], {})["effect"] = value["choices"][0]
        elif item.get("type") == "choices":
            choices[item["from_name"]] = value.get("choices", [])
    located = sorted((LocatedSpan(**r) for r in regions.values() if "label" in r), key=lambda s: (s.start, s.end))
    annotation = Annotation(
        spans=[Span(label=s.label, text=s.text, effect=s.effect) for s in located],
        **{field: choices[field][0] for field in CHOICE_FIELDS if choices.get(field)},
        flags=choices.get("flags", []),
    )
    return annotation, located

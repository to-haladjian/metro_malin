"""From annotated segments to impacts, with the assembly rules of the annotation guide (section 4):

1. a FROM pairs with the TO that follows it;
2. a TO without a new FROM before it reuses the last FROM (branches: "entre Javel et Versailles
   Château / St-Quentin" gives two impacts);
3. VIA and DIRECTION attach to the impact before them;
4. a WHOLE_LINE or STATION segment is an impact of its own.

Every approach is assembled by this same code, so impacts are compared on equal terms.
"""

from dataclasses import dataclass, field

from metro_malin.nlp.schema import Annotation


@dataclass
class Impact:
    effect: str
    scope: str  # whole_line, segment or station
    start: str | None = None
    end: str | None = None
    station: str | None = None
    via: list[str] = field(default_factory=list)
    direction: str | None = None


def impacts(annotation: Annotation) -> list[Impact]:
    out: list[Impact] = []
    last_from = None
    for span in annotation.spans:
        if span.label == "WHOLE_LINE":
            out.append(Impact(span.effect or "disrupted", "whole_line"))
        elif span.label == "STATION":
            out.append(Impact(span.effect or "disrupted", "station", station=span.text))
        elif span.label == "FROM":
            last_from = span
        elif span.label == "TO" and last_from is not None:
            out.append(Impact(last_from.effect or "disrupted", "segment", start=last_from.text, end=span.text))
        elif span.label == "VIA" and out:
            out[-1].via.append(span.text)
        elif span.label == "DIRECTION" and out:
            out[-1].direction = span.text
    return out

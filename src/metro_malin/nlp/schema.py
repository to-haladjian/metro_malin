"""The annotation of a traffic message, as defined in `docs/annotation_guide.md`.

One format for everyone: Label Studio exports, the LLM pre-annotation, and the three extraction
approaches (rules, CamemBERT, LLM) all produce an `Annotation`. Evaluation then compares them
field by field, and the assembly into disruptions for the graph is written once.

Values are in English (code); the guide explains them in French.
"""

from typing import Literal

from pydantic import BaseModel, Field

SpanLabel = Literal[
    "WHOLE_LINE", "FROM", "TO", "STATION", "VIA", "DIRECTION", "INCIDENT_AT", "BUS_FROM", "BUS_TO",
    "START_DATE", "END_DATE", "EXCLUDED_DATE", "START_TIME", "END_TIME", "RESUMPTION", "ALTERNATIVE",
]
Effect = Literal["interrupted", "not_served", "reduced_service", "train_held", "slowed", "disrupted", "diverted",
                 "access_closed"]
Cause = Literal["works", "technical", "operations", "passenger", "security", "strike", "weather", "event",
                "external", "unspecified"]
Days = Literal["unspecified", "all", "weekdays", "weekend"]
PartOfDay = Literal["unspecified", "daytime", "evening", "night"]
Flag = Literal["except_holidays", "open_ended", "replacement_bus", "crowding_warning"]

# Segments that anchor an impact: they carry its effect.
ANCHORS = ("WHOLE_LINE", "FROM", "STATION")


class Span(BaseModel):
    label: SpanLabel
    text: str = Field(description="exact excerpt of the message, copied character for character")
    effect: Effect | None = Field(None, description="only on WHOLE_LINE, FROM and STATION segments")


class Annotation(BaseModel):
    """Segments in reading order, then the message-level choices."""

    spans: list[Span] = Field(default_factory=list)
    cause: Cause = "unspecified"
    days: Days = "unspecified"
    part_of_day: PartOfDay = "unspecified"
    flags: list[Flag] = Field(default_factory=list)


class LocatedSpan(BaseModel):
    """A segment with its character offsets in the message (what Label Studio stores)."""

    label: SpanLabel
    start: int
    end: int
    text: str
    effect: Effect | None = None

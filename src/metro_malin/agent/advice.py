"""What the assistant returns: a typed answer, not free text, so the interface can show the
route and the evaluation can check every number against the tools' results."""

from typing import Literal

from pydantic import BaseModel, Field

AdviceKind = Literal["route", "crowding", "disruptions", "station", "clarification", "refusal", "no_route"]


class RouteChoice(BaseModel):
    lines: list[str] = Field(description="metro lines in riding order, e.g. ['13', '12']")
    total_minutes: float = Field(description="copied from plan_route")
    transfers: int
    crowd_exposure: float = Field(description="copied from plan_route")
    summary: str = Field(description="one short sentence, e.g. 'Ligne 13 jusqu'à Saint-Lazare, puis ligne 12'")


class Advice(BaseModel):
    kind: AdviceKind
    answer: str = Field(description="the reply to the traveller, in the language of the question")
    route: RouteChoice | None = Field(None, description="the recommended route, when kind is 'route'")
    alternatives: list[RouteChoice] = Field(default_factory=list)
    stations: list[int] = Field(default_factory=list, description="zdc_id of the stations the answer is about")
    caveats: list[str] = Field(default_factory=list, description="limits the traveller should know about")


class ToolCall(BaseModel):
    name: str
    args: dict


class AgentAnswer(BaseModel):
    advice: Advice
    tool_calls: list[ToolCall]
    model: str
    requests: int
    input_tokens: int
    output_tokens: int
    duration_ms: float

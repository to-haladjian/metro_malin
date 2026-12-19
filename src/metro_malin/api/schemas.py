"""Request and response models of the API (documented in /docs)."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

Effect = Literal["interrupted", "not_served", "slowed", "disrupted", "train_held", "reduced_service"]
Scenario = Literal["p50", "p90", "p50_strike"]


class Station(BaseModel):
    zdc_id: int
    name: str
    lines: list[str]


class Health(BaseModel):
    status: Literal["ok"]
    stations: int
    graph_nodes: int
    forecast_period: tuple[date, date] | None
    forecast_cutoff: date | None
    live_disruptions: bool


class HourlyCrowding(BaseModel):
    hour: int = Field(ge=0, le=23)
    entries: float
    crowding_index: float | None = Field(description="1 = the station's usual weekday peak hour")


class StationForecast(BaseModel):
    station: Station
    date: date
    day_type: str
    entries_p50: float
    entries_p90: float
    entries_if_strike: float
    hourly: list[HourlyCrowding]


class DisruptionIn(BaseModel):
    """A disruption to plan around: the whole line, a segment (both ends) or one station."""

    line: str
    effect: Effect
    from_station: int | None = None
    to_station: int | None = None
    station: int | None = None

    @model_validator(mode="after")
    def one_scope(self) -> "DisruptionIn":
        segment = self.from_station is not None or self.to_station is not None
        if segment and (self.from_station is None or self.to_station is None):
            raise ValueError("a segment needs both from_station and to_station")
        if segment and self.station is not None:
            raise ValueError("give either a segment or a station, not both")
        return self


class PlacedDisruptionOut(BaseModel):
    id: str | None = None
    line: str
    effect: str
    scope: str
    stations: list[Station]
    cause: str | None = None
    title: str | None = None
    message: str | None = None
    placed_by: str | None = Field(
        None, description='how it was placed: "llm" or "rules" (read from the text), "prim" (structured fields)')


class LiveDisruptions(BaseModel):
    at: datetime
    disruptions: list[PlacedDisruptionOut]
    not_placed: int = Field(description="published metro disruptions that could not be placed on the graph")


class RouteRequest(BaseModel):
    origin: int
    destination: int
    depart_at: datetime | None = Field(None, description="Paris time if no timezone; now when omitted")
    crowd_aversion: float = Field(
        0.0, ge=0, le=10, description="0 = time only; 1 = a minute at peak crowding counts double"
    )
    crowd_scenario: Scenario = "p50"
    disruptions: list[DisruptionIn] = []
    live_disruptions: bool = Field(False, description="also apply the metro disruptions currently published")
    k: int = Field(3, ge=1, le=5)


class Leg(BaseModel):
    kind: Literal["ride", "walk"]
    line: str | None
    from_station: Station
    to_station: Station
    minutes: float
    wait_minutes: float
    stops: int


class RouteOut(BaseModel):
    total_minutes: float
    ride_minutes: float
    wait_minutes: float
    walk_minutes: float
    transfers: int
    crowd_exposure: float
    cost: float
    lines: list[str]
    legs: list[Leg]
    stations: list[int] = Field(default_factory=list, description="zdc_id of every station passed, in order")


class Crowding(BaseModel):
    used: bool
    scenario: Scenario
    reason: str | None = None


class RouteResponse(BaseModel):
    origin: Station
    destination: Station
    depart_at: datetime
    crowding: Crowding
    disruptions_applied: list[PlacedDisruptionOut]
    routes: list[RouteOut]
    no_route_reason: str | None = None


class AskRequest(BaseModel):
    question: str = Field(min_length=2, max_length=500)

"""HTTP API of Métro Malin: `make api`, then http://127.0.0.1:8000/docs.

Read-only endpoints over the tables built by the pipeline (graph, forecast) and the live feed
of collected traffic messages. Everything is loaded once at startup (`lifespan`); every request
is logged as one JSON line with its latency, also returned in the `X-Process-Time-Ms` header.
"""

import logging
import time
import unicodedata
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from metro_malin.api import schemas
from metro_malin.api.resources import Resources, load_resources
from metro_malin.config import MissingSettingError
from metro_malin.forecast.crowding import crowding_index, network_profile
from metro_malin.graph.disruptions import DisruptionMappingError, LineDisruption, changes_for
from metro_malin.graph.prim_disruptions import PlacedDisruption
from metro_malin.graph.route import NoRouteError, Route
from metro_malin.logging_setup import setup_logging

PARIS = ZoneInfo("Europe/Paris")
logger = logging.getLogger("metro_malin.api")


def _fold(text: str) -> str:
    """Lowercase without accents, for forgiving station search."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def _now() -> datetime:
    return datetime.now(PARIS)


def _paris(when: datetime | None) -> datetime:
    if when is None:
        return _now()
    return when.replace(tzinfo=PARIS) if when.tzinfo is None else when.astimezone(PARIS)


def create_app(load: Callable[[], Resources] = load_resources, now: Callable[[], datetime] = _now) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging()
        app.state.resources = load()
        logger.info("API ready", extra={"extra": {"stations": len(app.state.resources.stations)}})
        yield

    app = FastAPI(
        title="Métro Malin",
        version="0.1.0",
        description="Crowding forecast and disruption-aware routing on the Paris metro.",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def latency(request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        elapsed = round((time.perf_counter() - start) * 1000, 1)
        response.headers["X-Process-Time-Ms"] = str(elapsed)
        logger.info("request", extra={"extra": {"method": request.method, "path": request.url.path,
                                                "status": response.status_code, "duration_ms": elapsed}})
        return response

    @app.exception_handler(MissingSettingError)
    async def not_configured(request: Request, exc: MissingSettingError):
        return JSONResponse(status_code=503, content={"detail": f"live disruptions are not configured ({exc})"})

    def resources(request: Request) -> Resources:
        return request.app.state.resources

    def station(res: Resources, zdc_id: int) -> schemas.Station:
        row = res.stations[res.stations["zdc_id"] == zdc_id]
        if row.empty:
            raise HTTPException(404, f"unknown metro station: {zdc_id}")
        name, lines = row.iloc[0]["name"], row.iloc[0]["lines"]
        return schemas.Station(zdc_id=zdc_id, name=name, lines=str(lines).split("|"))

    def placed_out(res: Resources, item: PlacedDisruption | LineDisruption) -> schemas.PlacedDisruptionOut:
        disruption = item.disruption if isinstance(item, PlacedDisruption) else item
        ids = [z for z in (disruption.from_zdc, disruption.to_zdc, disruption.station_zdc) if z is not None]
        extra = {}
        if isinstance(item, PlacedDisruption):
            extra = {"id": item.id, "cause": item.cause, "message": item.message}
        return schemas.PlacedDisruptionOut(line=disruption.line, effect=disruption.effect, scope=disruption.scope,
                                           stations=[station(res, z) for z in ids], **extra)

    def route_out(res: Resources, route: Route) -> schemas.RouteOut:
        legs = [
            schemas.Leg(kind=leg.kind, line=leg.line, from_station=station(res, leg.from_zdc),
                        to_station=station(res, leg.to_zdc), minutes=round(leg.minutes, 1),
                        wait_minutes=round(leg.wait_minutes, 1), stops=leg.stops)
            for leg in route.legs
        ]
        return schemas.RouteOut(
            total_minutes=round(route.total_minutes, 1), ride_minutes=round(route.ride_minutes, 1),
            wait_minutes=round(route.wait_minutes, 1), walk_minutes=round(route.walk_minutes, 1),
            transfers=route.transfers, crowd_exposure=round(route.crowd_exposure, 2), cost=round(route.cost, 1),
            lines=list(route.lines), legs=legs,
        )

    @app.get("/health", response_model=schemas.Health)
    def health(request: Request):
        res = resources(request)
        period = None
        if res.forecast is not None:
            period = (res.forecast["date"].min().date(), res.forecast["date"].max().date())
        cutoff = res.forecast_meta.get("cutoff")
        return schemas.Health(status="ok", stations=len(res.stations), graph_nodes=res.network.graph.number_of_nodes(),
                              forecast_period=period, forecast_cutoff=cutoff, live_disruptions=res.feed is not None)

    @app.get("/stations", response_model=list[schemas.Station])
    def stations(request: Request, q: str = Query("", description="part of the name, accents optional"),
                 limit: int = Query(20, ge=1, le=400)):
        res = resources(request)
        wanted = _fold(q.strip())
        rows = res.stations
        if wanted:
            rows = rows[rows["name"].map(_fold).str.contains(wanted, regex=False)]
        rows = rows.sort_values("name").head(limit)
        return [schemas.Station(zdc_id=int(z), name=n, lines=str(lines).split("|"))
                for z, n, lines in zip(rows["zdc_id"], rows["name"], rows["lines"])]

    @app.get("/stations/{zdc_id}/forecast", response_model=schemas.StationForecast)
    def station_forecast(request: Request, zdc_id: int, day: date = Query(..., alias="date")):
        res = resources(request)
        info = station(res, zdc_id)
        if res.forecast is None:
            raise HTTPException(503, "no forecast loaded (run `make forecast`)")
        rows = res.forecast[(res.forecast["zdc_id"] == zdc_id) & (res.forecast["date"] == pd.Timestamp(day))]
        if rows.empty:
            first, last = res.forecast["date"].min().date(), res.forecast["date"].max().date()
            raise HTTPException(404, f"no forecast for station {zdc_id} on {day} (forecast period {first} to {last})")
        row = rows.iloc[0]
        own = res.profiles[(res.profiles["zdc_id"] == zdc_id) & (res.profiles["day_type"] == row["day_type"])]
        shares = own.set_index("hour")["share"]
        if shares.empty:  # no profile of its own: the network average
            average = network_profile(res.profiles)
            shares = average[average["day_type"] == row["day_type"]].set_index("hour")["share"]
        peak = res.peaks.get(zdc_id)
        hourly = []
        for hour in range(24):
            entries = float(row["p50"] * shares.get(hour, 0.0))
            index = round(entries / peak, 2) if peak else None
            hourly.append(schemas.HourlyCrowding(hour=hour, entries=round(entries), crowding_index=index))
        return schemas.StationForecast(station=info, date=day, day_type=row["day_type"],
                                       entries_p50=row["p50"], entries_p90=row["p90"],
                                       entries_if_strike=row["p50_strike"], hourly=hourly)

    @app.get("/disruptions", response_model=schemas.LiveDisruptions)
    def disruptions(request: Request, at: datetime | None = None):
        res = resources(request)
        when = _paris(at) if at else now()
        placed, failed = res.live_disruptions(now(), when)
        return schemas.LiveDisruptions(at=when, disruptions=[placed_out(res, p) for p in placed], not_placed=failed)

    @app.post("/route", response_model=schemas.RouteResponse)
    def route(request: Request, body: schemas.RouteRequest):
        res = resources(request)
        origin, destination = station(res, body.origin), station(res, body.destination)
        if body.origin == body.destination:
            raise HTTPException(422, "origin and destination are the same station")
        when = _paris(body.depart_at) if body.depart_at else now()

        given = [LineDisruption(d.line, d.effect, d.from_station, d.to_station, d.station) for d in body.disruptions]
        live: list[PlacedDisruption] = res.live_disruptions(now(), when)[0] if body.live_disruptions else []
        try:
            changes = changes_for(res.network.graph, given + [p.disruption for p in live])
        except DisruptionMappingError as exc:
            raise HTTPException(422, str(exc)) from exc

        crowd, crowding = {}, schemas.Crowding(used=False, scenario=body.crowd_scenario)
        if res.forecast is None:
            crowding.reason = "no forecast loaded"
        else:
            try:
                crowd = crowding_index(res.forecast, res.profiles, res.peaks, when, body.crowd_scenario)
                crowding.used = True
            except LookupError:
                crowding.reason = "departure date outside the forecast period"

        applied = [placed_out(res, d) for d in given] + [placed_out(res, p) for p in live]
        response = dict(origin=origin, destination=destination, depart_at=when, crowding=crowding,
                        disruptions_applied=applied)
        try:
            routes = res.network.plan(body.origin, body.destination, when, crowd_aversion=body.crowd_aversion,
                                      crowding=crowd, changes=changes, k=body.k)
        except NoRouteError:
            return schemas.RouteResponse(**response, routes=[],
                                         no_route_reason="no metro route at that time (service closed or cut off)")
        return schemas.RouteResponse(**response, routes=[route_out(res, r) for r in routes])

    return app


app = create_app()

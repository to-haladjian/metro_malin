"""What the API and the agent both do: one implementation, so both give the same numbers.

Functions take the loaded `Resources` and return response models. Failures raise a
`ServiceError` carrying the HTTP status the API answers with; the agent turns them into a
message for the model instead.
"""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from metro_malin.api import schemas
from metro_malin.api.resources import Resources
from metro_malin.config import MissingSettingError
from metro_malin.forecast.crowding import crowding_index, network_profile
from metro_malin.graph.disruptions import DisruptionMappingError, LineDisruption, changes_for
from metro_malin.graph.prim_disruptions import PlacedDisruption
from metro_malin.graph.route import NoRouteError, Route
from metro_malin.linking import fold

PARIS = ZoneInfo("Europe/Paris")


class ServiceError(Exception):
    status = 400


class NotFound(ServiceError):
    status = 404


class Invalid(ServiceError):
    status = 422


class Unavailable(ServiceError):
    status = 503


def paris(when: datetime) -> datetime:
    return when.replace(tzinfo=PARIS) if when.tzinfo is None else when.astimezone(PARIS)


def station(res: Resources, zdc_id: int) -> schemas.Station:
    row = res.stations[res.stations["zdc_id"] == zdc_id]
    if row.empty:
        raise NotFound(f"unknown metro station: {zdc_id}")
    return schemas.Station(zdc_id=zdc_id, name=row.iloc[0]["name"], lines=str(row.iloc[0]["lines"]).split("|"))


def search_stations(res: Resources, query: str, limit: int = 20) -> list[schemas.Station]:
    wanted = fold(query.strip())
    rows = res.stations
    if wanted:
        rows = rows[rows["name"].map(fold).str.contains(wanted, regex=False)]
    rows = rows.sort_values("name").head(limit)
    return [schemas.Station(zdc_id=int(z), name=n, lines=str(lines).split("|"))
            for z, n, lines in zip(rows["zdc_id"], rows["name"], rows["lines"])]


def health(res: Resources) -> schemas.Health:
    period = None
    if res.forecast is not None:
        period = (res.forecast["date"].min().date(), res.forecast["date"].max().date())
    return schemas.Health(status="ok", stations=len(res.stations), graph_nodes=res.network.graph.number_of_nodes(),
                          forecast_period=period, forecast_cutoff=res.forecast_meta.get("cutoff"),
                          live_disruptions=res.feed is not None)


def station_forecast(res: Resources, zdc_id: int, day: date) -> schemas.StationForecast:
    info = station(res, zdc_id)
    if res.forecast is None:
        raise Unavailable("no forecast loaded (run `make forecast`)")
    rows = res.forecast[(res.forecast["zdc_id"] == zdc_id) & (res.forecast["date"] == pd.Timestamp(day))]
    if rows.empty:
        first, last = res.forecast["date"].min().date(), res.forecast["date"].max().date()
        raise NotFound(f"no forecast for station {zdc_id} on {day} (forecast period {first} to {last})")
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
    return schemas.StationForecast(station=info, date=day, day_type=row["day_type"], entries_p50=row["p50"],
                                   entries_p90=row["p90"], entries_if_strike=row["p50_strike"], hourly=hourly)


def placed_out(res: Resources, item: PlacedDisruption | LineDisruption) -> schemas.PlacedDisruptionOut:
    disruption = item.disruption if isinstance(item, PlacedDisruption) else item
    ids = [z for z in (disruption.from_zdc, disruption.to_zdc, disruption.station_zdc) if z is not None]
    extra = ({"id": item.id, "cause": item.cause, "message": item.message, "placed_by": item.placed_by}
             if isinstance(item, PlacedDisruption) else {})
    return schemas.PlacedDisruptionOut(line=disruption.line, effect=disruption.effect, scope=disruption.scope,
                                       stations=[station(res, z) for z in ids], **extra)


def _live(res: Resources, now: datetime, at: datetime) -> tuple[list[PlacedDisruption], int]:
    try:
        return res.live_disruptions(now, at)
    except MissingSettingError as exc:
        raise Unavailable(f"live disruptions are not configured ({exc})") from exc


def live_disruptions(res: Resources, now: datetime, at: datetime) -> schemas.LiveDisruptions:
    placed, failed = _live(res, now, at)
    return schemas.LiveDisruptions(at=at, disruptions=[placed_out(res, p) for p in placed], not_placed=failed)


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
        stations=[zdc for i, (zdc, _) in enumerate(route.path) if i == 0 or route.path[i - 1][0] != zdc],
    )


def plan_routes(res: Resources, body: schemas.RouteRequest, now: datetime) -> schemas.RouteResponse:
    origin, destination = station(res, body.origin), station(res, body.destination)
    if body.origin == body.destination:
        raise Invalid("origin and destination are the same station")
    when = paris(body.depart_at) if body.depart_at else now

    given = [LineDisruption(d.line, d.effect, d.from_station, d.to_station, d.station) for d in body.disruptions]
    live = _live(res, now, when)[0] if body.live_disruptions else []
    try:
        changes = changes_for(res.network.graph, given + [p.disruption for p in live])
    except DisruptionMappingError as exc:
        raise Invalid(str(exc)) from exc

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

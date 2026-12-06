"""HTTP API of Métro Malin: `make api`, then http://127.0.0.1:8000/docs.

Read-only endpoints over the tables built by the pipeline (graph, forecast) and the live feed
of collected traffic messages, plus the assistant (`/agent/ask`, protected by an API key).
Everything is loaded once at startup (`lifespan`); every request is logged as one JSON line
with its latency, also returned in the `X-Process-Time-Ms` header. The logic lives in
`services`, shared with the agent's tools.
"""

import hmac
import logging
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import date, datetime

from fastapi import FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse

from metro_malin.api import schemas, services
from metro_malin.api.resources import Resources, load_resources
from metro_malin.api.services import PARIS, ServiceError, Unavailable, paris
from metro_malin.config import MissingSettingError, optional_env
from metro_malin.logging_setup import setup_logging

logger = logging.getLogger("metro_malin.api")


def _now() -> datetime:
    return datetime.now(PARIS)


def _default_agent():
    from metro_malin.agent.agent import build_agent
    from metro_malin.agent.models import agent_model

    return build_agent(agent_model())


def create_app(
    load: Callable[[], Resources] = load_resources,
    now: Callable[[], datetime] = _now,
    agent_factory: Callable[[], object] = _default_agent,
) -> FastAPI:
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
    app.state.now = now

    @app.middleware("http")
    async def latency(request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        elapsed = round((time.perf_counter() - start) * 1000, 1)
        response.headers["X-Process-Time-Ms"] = str(elapsed)
        logger.info("request", extra={"extra": {"method": request.method, "path": request.url.path,
                                                "status": response.status_code, "duration_ms": elapsed}})
        return response

    @app.exception_handler(ServiceError)
    async def service_error(request: Request, exc: ServiceError):
        return JSONResponse(status_code=exc.status, content={"detail": str(exc)})

    def resources(request: Request) -> Resources:
        return request.app.state.resources

    @app.get("/health", response_model=schemas.Health)
    def health(request: Request):
        return services.health(resources(request))

    @app.get("/stations", response_model=list[schemas.Station])
    def stations(request: Request, q: str = Query("", description="part of the name, accents optional"),
                 limit: int = Query(20, ge=1, le=400)):
        return services.search_stations(resources(request), q, limit)

    @app.get("/stations/{zdc_id}/forecast", response_model=schemas.StationForecast)
    def station_forecast(request: Request, zdc_id: int, day: date = Query(..., alias="date")):
        return services.station_forecast(resources(request), zdc_id, day)

    @app.get("/disruptions", response_model=schemas.LiveDisruptions)
    def disruptions(request: Request, at: datetime | None = None):
        current = now()
        return services.live_disruptions(resources(request), current, paris(at) if at else current)

    @app.post("/route", response_model=schemas.RouteResponse)
    def route(request: Request, body: schemas.RouteRequest):
        return services.plan_routes(resources(request), body, now())

    @app.post("/agent/ask", responses={401: {"description": "missing or wrong X-API-Key"}})
    def agent_ask(request: Request, body: schemas.AskRequest, x_api_key: str | None = Header(None)):
        """Ask the assistant (LLM). Protected by the `X-API-Key` header: each question uses the
        model provider's free quota."""
        from pydantic_ai.exceptions import AgentRunError, ModelAPIError

        from metro_malin.agent.agent import AgentDeps, ask
        from metro_malin.linking import StationLinker

        expected = optional_env("API_KEY")
        if not expected:
            raise Unavailable("the assistant is disabled: set API_KEY")
        if not x_api_key or not hmac.compare_digest(x_api_key, expected):
            return JSONResponse(status_code=401, content={"detail": "missing or wrong X-API-Key"})
        state = request.app.state
        if getattr(state, "agent", None) is None:
            try:
                state.agent = agent_factory()
            except MissingSettingError as exc:
                raise Unavailable(f"the assistant is not configured ({exc})") from exc
            state.linker = StationLinker(resources(request).stations)
        deps = AgentDeps(resources(request), state.linker, now)
        try:
            answer = ask(state.agent, deps, body.question)
        except (ModelAPIError, AgentRunError) as exc:
            logger.warning("assistant failed", extra={"extra": {"error": type(exc).__name__}})
            raise Unavailable(f"the assistant is unavailable right now ({type(exc).__name__})") from exc
        return answer.model_dump(mode="json")

    return app


app = create_app()

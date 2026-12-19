"""What the API loads once at startup: graph, forecast, profiles, and the live disruption feed.

Live disruptions are placed from the text of their message when it can be read: the LLM extraction
stored at collection time, else the rules, run here (`graph.text_disruptions`). When the text gives
nothing that can be placed, the structured PRIM fields are used (`graph.prim_disruptions`)."""

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from metro_malin.collect.prim import parse_datetime
from metro_malin.config import MissingSettingError, optional_env
from metro_malin.graph.disruptions import DisruptionMappingError
from metro_malin.graph.prim_disruptions import PlacedDisruption, place, platform_index
from metro_malin.graph.route import Network
from metro_malin.graph.text_disruptions import LineLinkers, place_from_text
from metro_malin.nlp.rules import extract
from metro_malin.nlp.schema import Annotation

logger = logging.getLogger(__name__)

# A message is still published if the collector saw it in its last two runs (every 15 minutes).
STILL_PUBLISHED = timedelta(minutes=35)
FEED_CACHE_SECONDS = 60

RecordSource = Callable[[datetime], list[dict]]  # (seen since) -> collected metro disruption records


@dataclass
class LiveFeed:
    """Currently published metro disruptions, read from the collector's database and cached
    for a minute so that a burst of requests does not hit the database each time."""

    source: RecordSource
    clock: Callable[[], float] = time.monotonic
    _cache: tuple[float, list[dict]] | None = field(default=None, repr=False)

    def records(self, now: datetime) -> list[dict]:
        if self._cache is None or self.clock() - self._cache[0] > FEED_CACHE_SECONDS:
            self._cache = (self.clock(), self.source(now - STILL_PUBLISHED))
        return self._cache[1]


def applies_at(record: dict, at: datetime) -> bool:
    """True when one of the record's periods covers `at` (or when it has none)."""
    periods = record.get("application_periods") or []
    if not periods:
        return True
    for period in periods:
        begin, end = parse_datetime(period.get("begin")), parse_datetime(period.get("end"))
        if (begin is None or begin <= at) and (end is None or at <= end):
            return True
    return False


@dataclass
class Resources:
    network: Network
    stations: pd.DataFrame  # zdc_id, name, lines ("1|4|7"), lat, lon
    platforms: dict[str, tuple[int, str]]
    forecast: pd.DataFrame | None = None
    profiles: pd.DataFrame | None = None
    peaks: pd.Series | None = None
    forecast_meta: dict = field(default_factory=dict)
    feed: LiveFeed | None = None
    lines: pd.DataFrame | None = None  # line, color, text_color
    linkers: LineLinkers | None = field(default=None, repr=False)

    def place_record(self, record: dict) -> list[PlacedDisruption]:
        """Placed from the text (stored LLM extraction, else the rules), else from the structured
        fields. Raises DisruptionMappingError when neither works."""
        stored = record.get("extraction")
        if stored is not None:
            annotation, method = Annotation.model_validate(stored["annotation"]), stored["method"]
        elif record.get("message"):
            annotation, method = extract(record["message"]), "rules"
        else:
            annotation = None
        if annotation is not None:
            if self.linkers is None:
                self.linkers = LineLinkers(self.stations)
            try:
                return place_from_text(record, annotation, self.linkers, self.network.graph, method)
            except DisruptionMappingError:
                pass
        return place(record, self.platforms, self.network.graph)

    def live_disruptions(self, now: datetime, at: datetime) -> tuple[list[PlacedDisruption], int]:
        """(placed disruptions applying at `at`, number that could not be placed)."""
        if self.feed is None:
            raise MissingSettingError("DATABASE_URL")
        placed, failed = [], 0
        for record in self.feed.records(now):
            if not applies_at(record, at):
                continue
            try:
                placed += self.place_record(record)
            except ValueError:
                failed += 1
        return placed, failed


def database_source() -> RecordSource | None:
    """Live feed from the collector's database, or None when DATABASE_URL is not set."""
    url = optional_env("DATABASE_URL")
    if not url:
        return None
    from metro_malin.collect.store import disruption_records, make_engine

    engine = make_engine(url)
    return lambda since: disruption_records(engine, seen_since=since, mode="Metro", with_extractions=True)


def load_resources(processed_dir: Path | None = None) -> Resources:
    """Tables built by `make data`, `make graph` and `make forecast` (or the serving bundle, see
    `serving.data_dir`). The forecast is optional: without it, routes are computed on time only."""
    from metro_malin.serving import data_dir

    processed_dir = processed_dir or data_dir()
    stations = pd.read_parquet(processed_dir / "stations.parquet")
    network = Network.from_tables(
        pd.read_parquet(processed_dir / "metro_edges.parquet"),
        pd.read_parquet(processed_dir / "metro_headways.parquet"),
        stations,
    )
    platforms_file = processed_dir / "metro_platforms.parquet"
    if not platforms_file.exists():  # tables built before metro_platforms existed
        platforms_file = processed_dir / "metro_stop_times.parquet"
    platforms = pd.read_parquet(platforms_file, columns=["stop_id", "zdc_id", "line"])
    resources = Resources(network, stations[["zdc_id", "name", "lines", "lat", "lon"]], platform_index(platforms))
    lines_file = processed_dir / "metro_lines.parquet"
    if lines_file.exists():
        resources.lines = pd.read_parquet(lines_file)
    forecast_file = processed_dir / "forecast_daily.parquet"
    if forecast_file.exists():
        resources.forecast = pd.read_parquet(forecast_file)
        resources.profiles = pd.read_parquet(processed_dir / "hourly_profiles.parquet")
        resources.peaks = pd.read_parquet(processed_dir / "usual_peak.parquet").set_index("zdc_id")["peak_entries"]
        meta_file = processed_dir / "forecast_model" / "metadata.json"
        resources.forecast_meta = json.loads(meta_file.read_text()) if meta_file.exists() else {}
    else:
        logger.warning("No forecast table: routes will ignore crowding (run `make forecast`)")
    source = database_source()
    resources.feed = LiveFeed(source) if source else None
    return resources

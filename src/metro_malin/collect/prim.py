"""Client for the PRIM "Messages Info Trafic – requête globale" API and normalisation of its response.

Response format (checked against a real capture, see tests/fixtures/disruptions_real.json):

    {
      "lastUpdatedDate": "2026-11-30T18:04:18.183Z",
      "disruptions": [{"id", "applicationPeriods": [{"begin", "end"}], "lastUpdate",
                       "cause", "severity", "tags", "title", "message", "shortMessage"}],
      "lines": [{"id", "name", "shortName", "mode", "networkId",
                 "impactedObjects": [{"type", "id", "name", "disruptionIds": [...]}]}]
    }

Disruptions and lines are two separate lists linked by `disruptionIds`; the parser joins
them so that each disruption carries the lines and stops it affects. Object types seen:
`line`, `stop_point`, `network`. Keys are accepted in camelCase or snake_case, so a minor
format change does not break collection.
"""

import html
import logging
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, Field

from metro_malin.config import HTTP_TIMEOUT_S, PRIM_BASE_URL, PRIM_DISRUPTIONS_PATH

logger = logging.getLogger(__name__)

PARIS = ZoneInfo("Europe/Paris")
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class PrimError(RuntimeError):
    """The PRIM call failed (non-retryable status, or all attempts exhausted)."""


# ---------------------------------------------------------------------------
# Normalised model
# ---------------------------------------------------------------------------


class ApplicationPeriod(BaseModel):
    begin: datetime | None = None
    end: datetime | None = None


class ImpactedObject(BaseModel):
    type: str | None = None
    id: str
    name: str | None = None


class ImpactedLine(BaseModel):
    id: str
    name: str | None = None
    short_name: str | None = None
    mode: str | None = None
    objects: list[ImpactedObject] = Field(default_factory=list)


class DisruptionRecord(BaseModel):
    id: str
    cause: str | None = None
    severity: str | None = None
    title: str | None = None
    short_message: str | None = None
    message: str | None = None
    tags: list[str] = Field(default_factory=list)
    last_update: datetime | None = None
    application_periods: list[ApplicationPeriod] = Field(default_factory=list)
    impacted_lines: list[ImpactedLine] = Field(default_factory=list)
    raw: dict[str, Any] = Field(default_factory=dict)

    @property
    def modes(self) -> set[str]:
        return {line.mode for line in self.impacted_lines if line.mode}


# ---------------------------------------------------------------------------
# HTTP call
# ---------------------------------------------------------------------------


def fetch_disruptions(
    api_key: str,
    *,
    client: httpx.Client | None = None,
    base_url: str = PRIM_BASE_URL,
    max_attempts: int = 4,
    backoff_s: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Fetch every current or scheduled disruption in a single request.

    Retries on 429/5xx and on network errors (timeouts included), with exponential
    backoff, or the `Retry-After` delay when provided. A 401/403 is not retried: it means
    an invalid token, a missing subscription or a block. The token never appears in
    error messages or logs.
    """
    url = base_url.rstrip("/") + PRIM_DISRUPTIONS_PATH
    headers = {"apikey": api_key, "Accept": "application/json"}
    owns_client = client is None
    client = client or httpx.Client(timeout=HTTP_TIMEOUT_S)
    last_error = "no attempt made"
    try:
        for attempt in range(1, max_attempts + 1):
            delay = backoff_s * 2 ** (attempt - 1)
            try:
                response = client.get(url, headers=headers)
            except httpx.TransportError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                if response.status_code == 200:
                    return response.json()
                if response.status_code not in RETRYABLE_STATUS:
                    raise PrimError(f"HTTP {response.status_code}: {response.text[:200]}")
                last_error = f"HTTP {response.status_code}"
                retry_after = response.headers.get("Retry-After", "")
                if retry_after.isdigit():
                    delay = float(retry_after)
            logger.warning("PRIM call failed, retrying", extra={"extra": {"attempt": attempt, "error": last_error}})
            if attempt < max_attempts:
                sleep(delay)
        raise PrimError(f"failed after {max_attempts} attempts: {last_error}")
    finally:
        if owns_client:
            client.close()


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")


def strip_html(text: str | None) -> str | None:
    """Remove HTML tags and collapse whitespace; None stays None."""
    if text is None:
        return None
    text = _TAG.sub(" ", text.replace("<br>", "\n"))
    return _SPACES.sub(" ", html.unescape(text)).strip() or None


def parse_datetime(value: str | None) -> datetime | None:
    """Accept the compact PRIM/Navitia format (20261130T060000) and ISO 8601.

    A timestamp without a timezone is read as Paris local time. An unreadable value
    gives None rather than failing the whole collection.
    """
    if not value:
        return None
    for parse in (lambda v: datetime.strptime(v, "%Y%m%dT%H%M%S"), datetime.fromisoformat):
        try:
            parsed = parse(value)
        except ValueError:
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=PARIS)
    logger.warning("Unreadable PRIM date", extra={"extra": {"value": value}})
    return None


def _get(data: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """First key present among `keys` (camelCase first, then snake_case)."""
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return default


def parse_disruptions(payload: dict[str, Any]) -> list[DisruptionRecord]:
    """Join `disruptions` and `lines`, returning one normalised disruption per id."""
    if not isinstance(payload, dict) or "disruptions" not in payload:
        raise ValueError("Unexpected PRIM response: 'disruptions' key missing")

    # disruption id -> line id -> ImpactedLine
    impacts: dict[str, dict[str, ImpactedLine]] = {}
    for line in payload.get("lines") or []:
        line_id = _get(line, "id")
        if not line_id:
            continue
        for obj in _get(line, "impactedObjects", "impacted_objects", default=[]):
            impacted = ImpactedObject(
                type=_get(obj, "type"), id=str(_get(obj, "id", default="")), name=_get(obj, "name")
            )
            for disruption_id in _get(obj, "disruptionIds", "disruption_ids", default=[]):
                per_line = impacts.setdefault(disruption_id, {})
                target = per_line.setdefault(
                    line_id,
                    ImpactedLine(
                        id=line_id,
                        name=_get(line, "name"),
                        short_name=_get(line, "shortName", "short_name"),
                        mode=_get(line, "mode"),
                    ),
                )
                if impacted.id and impacted.id not in {o.id for o in target.objects}:
                    target.objects.append(impacted)

    records: dict[str, DisruptionRecord] = {}
    for item in payload["disruptions"]:
        disruption_id = _get(item, "id")
        if not disruption_id:
            continue
        periods = [
            ApplicationPeriod(begin=parse_datetime(_get(p, "begin")), end=parse_datetime(_get(p, "end")))
            for p in _get(item, "applicationPeriods", "application_periods", default=[])
        ]
        records[disruption_id] = DisruptionRecord(
            id=disruption_id,
            cause=_get(item, "cause"),
            severity=_get(item, "severity"),
            title=strip_html(_get(item, "title")),
            short_message=strip_html(_get(item, "shortMessage", "short_message")),
            message=strip_html(_get(item, "message")),
            tags=list(_get(item, "tags", default=[])),
            last_update=parse_datetime(_get(item, "lastUpdate", "last_update")),
            application_periods=periods,
            impacted_lines=list(impacts.get(disruption_id, {}).values()),
            raw=item,
        )
    return list(records.values())

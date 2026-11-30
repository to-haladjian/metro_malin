"""One collector run: PRIM call -> normalisation -> upsert -> run log."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from metro_malin.collect.prim import fetch_disruptions, parse_disruptions
from metro_malin.collect.store import CollectorRun, init_db, record_run, upsert_disruptions

logger = logging.getLogger(__name__)


@dataclass
class RunResult:
    status: str
    n_messages: int = 0
    n_new: int = 0
    duration_ms: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def collect_once(
    api_key: str,
    engine: Engine,
    *,
    fetch: Callable[[str], dict[str, Any]] = fetch_disruptions,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> RunResult:
    """Collect once and log the run in `collector_runs`, even when it fails.

    A PRIM or format error is caught and logged (status `error`); only an unreachable
    database propagates, since nothing can be logged then.
    """
    started = time.perf_counter()
    run_at = now()
    init_db(engine)
    result = RunResult(status="ok")
    try:
        records = parse_disruptions(fetch(api_key))
        with Session(engine) as session, session.begin():
            result.n_new = upsert_disruptions(session, records, seen_at=run_at)
        result.n_messages = len(records)
    except Exception as exc:  # any error is logged, then reported through the exit code
        result.status = "error"
        result.error = f"{type(exc).__name__}: {exc}"[:1000]
    result.duration_ms = int((time.perf_counter() - started) * 1000)

    with Session(engine) as session, session.begin():
        record_run(session, CollectorRun(
            run_at=run_at,
            status=result.status,
            n_messages=result.n_messages,
            n_new=result.n_new,
            duration_ms=result.duration_ms,
            error=result.error,
        ))

    level = logging.INFO if result.ok else logging.ERROR
    logger.log(level, "PRIM collection finished", extra={"extra": result.__dict__})
    return result

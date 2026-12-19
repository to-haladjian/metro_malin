"""Extract collected metro messages with the LLM, once each, and store the result.

Runs after each collection (`scripts/extract_messages.py`). The routing then reads the stored
extraction; a message not extracted yet (new, quota reached, provider down) is read by the rules
instead, so routing never waits for the LLM.

Volume: about 64 new distinct metro messages a day (at most 119 over the first three weeks of
collection), under the 500 daily requests of the Gemini free tier, which the assistant shares. A
run handles at most `budget` messages, the most recently seen first, and stops at the first
"try again later" answer: the remaining ones are taken up by the next run.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from metro_malin.collect.store import disruption_records, extractions, message_key, save_extraction
from metro_malin.nlp.schema import Annotation

logger = logging.getLogger(__name__)

DEFAULT_BUDGET = 30  # about 2 minutes at one request every 4.2 s

Annotator = Callable[[str | None, str], Annotation]  # (title, message) -> annotation


@dataclass
class ExtractionRun:
    pending: int = 0
    extracted: int = 0
    failed: int = 0
    stopped: str | None = None


def pending_messages(engine: Engine, since: datetime, mode: str = "Metro") -> list[dict]:
    """Records seen since `since` whose text has no stored extraction, one per text, most
    recently seen first."""
    records = [r for r in disruption_records(engine, seen_since=since, mode=mode) if r["message"]]
    done = extractions(engine, [message_key(r["message"]) for r in records])
    todo: dict[str, dict] = {}
    for record in sorted(records, key=lambda r: r["last_seen_at"], reverse=True):
        key = message_key(record["message"])
        if key not in done and key not in todo:
            todo[key] = record
    return list(todo.values())


def extract_pending(engine: Engine, annotate: Annotator, *, model: str, since: datetime, now: datetime,
                    budget: int = DEFAULT_BUDGET, stop_on: Callable[[BaseException], bool] = lambda exc: False,
                    ) -> ExtractionRun:
    """Extract and store up to `budget` pending messages. A message that fails is counted and
    retried by a later run; an error for which `stop_on` is true (rate limit, provider down) ends
    the run."""
    todo = pending_messages(engine, since)
    run = ExtractionRun(pending=len(todo))
    for record in todo[:budget]:
        try:
            annotation = annotate(record["title"], record["message"])
        except Exception as exc:  # a batch job: one bad message must not stop the others
            if stop_on(exc):
                run.stopped = type(exc).__name__
                break
            run.failed += 1
            logger.warning("extraction failed", extra={"extra": {"id": record["id"], "error": type(exc).__name__}})
            continue
        with Session(engine) as session, session.begin():
            save_extraction(session, record["message"], annotation.model_dump(mode="json"), method="llm",
                            model=model, at=now)
        run.extracted += 1
    logger.info("message extraction finished", extra={"extra": run.__dict__})
    return run

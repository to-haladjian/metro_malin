"""Extract the newly collected metro messages with the LLM (run by the collection workflow).

Exit code: 0 when the run went through (including "no LLM key": routing then reads messages with
the rules) or stopped on a rate limit; 1 when every attempted extraction failed; 2 when the
database is not configured.
"""

import argparse
import logging
import sys
from datetime import datetime, timedelta, timezone

from metro_malin.collect.store import init_db, make_engine
from metro_malin.config import MissingSettingError, optional_env, require_env
from metro_malin.logging_setup import setup_logging
from metro_malin.nlp.live import DEFAULT_BUDGET, extract_pending

logger = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since-hours", type=float, default=1.0,
                        help="messages seen in the last hours (default: those still published)")
    parser.add_argument("--budget", type=int, default=DEFAULT_BUDGET, help="most messages extracted in this run")
    args = parser.parse_args(argv)
    setup_logging()
    try:
        engine = make_engine(require_env("DATABASE_URL"))
    except (MissingSettingError, ValueError) as exc:
        logger.error(str(exc))
        return 2

    from metro_malin.agent.models import DEFAULT_AGENT_MODEL, agent_model, retryable
    from metro_malin.nlp.llm import annotate, build_annotator

    spec = optional_env("AGENT_MODEL") or DEFAULT_AGENT_MODEL
    try:
        annotator = build_annotator(agent_model(spec))
    except MissingSettingError as exc:
        logger.warning("no LLM configured, messages stay read by the rules", extra={"extra": {"reason": str(exc)}})
        return 0

    init_db(engine)
    now = datetime.now(timezone.utc)
    run = extract_pending(engine, lambda title, message: annotate(annotator, title, message), model=spec,
                          since=now - timedelta(hours=args.since_hours), now=now, budget=args.budget,
                          stop_on=retryable)
    return 1 if run.failed and not run.extracted and not run.stopped else 0


if __name__ == "__main__":
    sys.exit(main())

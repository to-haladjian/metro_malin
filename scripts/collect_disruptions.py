"""Single collection of PRIM traffic messages into the database (run by the GitHub Actions cron).

Exit code: 0 if the collection succeeded, 1 otherwise (the workflow then fails and opens an
issue), 2 if the configuration is incomplete or invalid.
"""

import logging
import sys

from metro_malin.collect.run import collect_once
from metro_malin.collect.store import make_engine
from metro_malin.config import MissingSettingError, require_env
from metro_malin.logging_setup import setup_logging


def main() -> int:
    setup_logging()
    try:
        api_key = require_env("PRIM_API_KEY")
        engine = make_engine(require_env("DATABASE_URL"))
    except (MissingSettingError, ValueError) as exc:
        logging.getLogger(__name__).error(str(exc))
        return 2
    result = collect_once(api_key, engine)
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())

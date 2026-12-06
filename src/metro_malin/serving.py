"""Serving bundle: the few tables the API and the interface need, small enough to version.

`python -m metro_malin.serving` (`make bundle`) copies them from `data/processed/` to
`data/serving/` with a manifest (size, SHA-256, forecast cutoff). The deployed interface
(Streamlit Community Cloud) and the Docker image read the bundle: they have no pipeline to
rebuild the tables.

Where tables are read from (`data_dir`): `METRO_MALIN_DATA_DIR` when set, else `data/processed/`
when it holds the tables (development, always the freshest), else `data/serving/`.
"""

import argparse
import hashlib
import json
import logging
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from metro_malin.config import DATA_DIR, PROCESSED_DIR, optional_env
from metro_malin.logging_setup import setup_logging

logger = logging.getLogger(__name__)

SERVING_DIR = DATA_DIR / "serving"
REQUIRED = ["stations.parquet", "metro_edges.parquet", "metro_headways.parquet", "metro_platforms.parquet",
            "metro_lines.parquet"]
FORECAST = ["forecast_daily.parquet", "hourly_profiles.parquet", "usual_peak.parquet", "forecast_model/metadata.json"]
MANIFEST = "manifest.json"
MAX_BUNDLE_BYTES = 5_000_000  # a guard: the bundle is versioned in git


def data_dir() -> Path:
    override = optional_env("METRO_MALIN_DATA_DIR")
    if override:
        return Path(override)
    if (PROCESSED_DIR / "stations.parquet").exists():
        return PROCESSED_DIR
    return SERVING_DIR


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_bundle(source: Path = PROCESSED_DIR, target: Path = SERVING_DIR) -> dict:
    """Copy the serving tables and write the manifest. The forecast is optional (routes then
    ignore crowding); the graph tables are required."""
    missing = [name for name in REQUIRED if not (source / name).exists()]
    if missing:
        raise FileNotFoundError(f"missing in {source}: {', '.join(missing)} (run `make data` and `make graph`)")
    names = REQUIRED + [name for name in FORECAST if (source / name).exists()]
    files = {}
    for name in names:
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, destination)
        files[name] = {"bytes": destination.stat().st_size, "sha256": _sha256(destination)}
    total = sum(f["bytes"] for f in files.values())
    if total > MAX_BUNDLE_BYTES:
        raise ValueError(f"serving bundle of {total} bytes exceeds {MAX_BUNDLE_BYTES}: too big to version")
    manifest = {"built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "total_bytes": total,
                "files": files}
    meta = source / "forecast_model" / "metadata.json"
    if meta.exists():
        forecast = json.loads(meta.read_text(encoding="utf-8"))
        manifest["forecast"] = {key: forecast.get(key) for key in ("cutoff", "forecast_period", "strike_factor")}
    (target / MANIFEST).write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args()
    setup_logging()
    try:
        manifest = build_bundle()
    except (FileNotFoundError, ValueError) as exc:
        logger.error(str(exc))
        return 1
    logger.info("Serving bundle written", extra={"extra": {"files": len(manifest["files"]),
                                                           "total_bytes": manifest["total_bytes"],
                                                           "forecast": manifest.get("forecast")}})
    return 0


if __name__ == "__main__":
    sys.exit(main())

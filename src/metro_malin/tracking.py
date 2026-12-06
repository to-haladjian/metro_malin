"""Experiment tracking with MLflow, local and free.

Runs are stored in a SQLite database (`mlflow.db`) and their files in `mlruns/`, both at the
project root and ignored by git. `make mlflow-ui` opens the MLflow interface on them.

Tracking is optional: without MLflow installed, or with `METRO_MALIN_TRACKING=off`, every
function here does nothing, so the pipeline never depends on it. `MLFLOW_TRACKING_URI`, when
set, overrides the local database.

Usage:

    with tracked_run("forecast-evaluation", "chronological folds"):
        log_params({...})
        log_metrics(flatten(report))
"""

import json
import os
import subprocess
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from metro_malin.config import PROJECT_ROOT

TRACKING_DB = PROJECT_ROOT / "mlflow.db"
ARTIFACT_ROOT = PROJECT_ROOT / "mlruns"
_SWITCH = "METRO_MALIN_TRACKING"


def enabled() -> bool:
    if os.environ.get(_SWITCH, "on").lower() in ("off", "0", "false", "no"):
        return False
    try:
        import mlflow  # noqa: F401
    except ImportError:
        return False
    return True


def _active() -> bool:
    if not enabled():
        return False
    import mlflow

    return mlflow.active_run() is not None


def git_commit() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=PROJECT_ROOT, capture_output=True,
                             text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def git_dirty() -> bool | None:
    """True when the working tree has uncommitted changes: the run then cannot be reproduced
    from `git_commit` alone."""
    try:
        out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=PROJECT_ROOT,
                             capture_output=True, text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return bool(out.stdout.strip())


@contextmanager
def tracked_run(experiment: str, run_name: str, tags: Mapping[str, str] | None = None) -> Iterator[str | None]:
    """Open an MLflow run (yields its id), or do nothing when tracking is off (yields None)."""
    if not enabled():
        yield None
        return
    import mlflow

    mlflow.set_tracking_uri(os.environ.get("MLFLOW_TRACKING_URI") or f"sqlite:///{TRACKING_DB}")
    found = mlflow.get_experiment_by_name(experiment)
    experiment_id = (
        found.experiment_id if found
        else mlflow.create_experiment(experiment, artifact_location=ARTIFACT_ROOT.as_uri())
    )
    dirty = git_dirty()
    all_tags = {
        "git_commit": git_commit() or "unknown",
        "git_dirty": "unknown" if dirty is None else str(dirty).lower(),
        **(tags or {}),
    }
    with mlflow.start_run(experiment_id=experiment_id, run_name=run_name, tags=all_tags) as run:
        yield run.info.run_id


def flatten(tree: Mapping, prefix: str = "") -> dict[str, float]:
    """Numeric leaves of a nested report as {"a.b.c": value}; lists of two numbers (intervals)
    become `.low` and `.high`; everything else is skipped."""
    out: dict[str, float] = {}
    for key, value in tree.items():
        name = f"{prefix}{key}"
        if isinstance(value, bool):
            continue
        if isinstance(value, int | float):
            out[name] = float(value)
        elif isinstance(value, Mapping):
            out.update(flatten(value, f"{name}."))
        elif isinstance(value, list | tuple) and len(value) == 2 and all(isinstance(v, int | float) for v in value):
            out[f"{name}.low"], out[f"{name}.high"] = float(value[0]), float(value[1])
    return out


def log_params(params: Mapping[str, object]) -> None:
    if _active():
        import mlflow

        mlflow.log_params({key: str(value)[:500] for key, value in params.items()})


def log_metrics(metrics: Mapping[str, float]) -> None:
    if _active():
        import mlflow

        mlflow.log_metrics(dict(metrics))


def log_dict(content: Mapping, path: str) -> None:
    if _active():
        import mlflow

        mlflow.log_text(json.dumps(content, indent=1, default=str), path)


def log_text(text: str, path: str) -> None:
    if _active():
        import mlflow

        mlflow.log_text(text, path)


def log_file(local_path: Path, directory: str | None = None) -> None:
    if _active():
        import mlflow

        mlflow.log_artifact(str(local_path), directory)

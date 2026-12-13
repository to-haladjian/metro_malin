"""Pre-annotate the training tasks with the LLM: `python -m metro_malin.nlp.preannotate`.

Reads `data/annotation/train_tasks.json` and writes `train_tasks_preannotated.json`: the same tasks
with a Label Studio prediction each, to import into the training-set project, where every
suggestion is checked and corrected by hand. Never run on the test tasks: the test set is
annotated by hand only (`docs/annotation_guide.md`, section 7).

The output is saved after every task and a rerun skips the tasks already done, so that a daily
quota of the free model only delays the work.
"""

import argparse
import json
import logging
import sys
from pathlib import Path

from metro_malin.logging_setup import setup_logging
from metro_malin.nlp.corpus import ANNOTATION_DIR
from metro_malin.nlp.label_studio import to_prediction
from metro_malin.nlp.llm import annotate, build_annotator

logger = logging.getLogger(__name__)

TASKS = ANNOTATION_DIR / "train_tasks.json"
OUTPUT = ANNOTATION_DIR / "train_tasks_preannotated.json"


def preannotate(agent, tasks: list[dict], done: dict[str, dict], model_version: str, save) -> dict:
    """Add a prediction to every task not in `done`; returns counts for the report."""
    counts = {"tasks": len(tasks), "already_done": 0, "annotated": 0, "failed": 0, "spans": 0, "spans_not_found": 0}
    out = []
    for task in tasks:
        task_id = task["data"]["id"]
        if task_id in done:
            out.append(done[task_id])
            counts["already_done"] += 1
            continue
        try:
            annotation = annotate(agent, task["data"].get("title"), task["data"]["message"])
        except Exception as exc:  # noqa: BLE001 - a task the model could not do is left for later
            logger.warning("task not annotated", extra={"extra": {"id": task_id, "error": type(exc).__name__}})
            counts["failed"] += 1
            out.append(task)
            continue
        prediction, missing = to_prediction(annotation, task["data"]["message"], model_version)
        counts["annotated"] += 1
        counts["spans"] += len(annotation.spans)
        counts["spans_not_found"] += len(missing)
        if missing:
            logger.info("excerpts not found", extra={"extra": {"id": task_id, "texts": [s.text for s in missing]}})
        out.append({**task, "predictions": [prediction]})
        save(out + [done.get(t["data"]["id"], t) for t in tasks[len(out):]])
    save(out)
    return counts


def completed(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    return {t["data"]["id"]: t for t in json.loads(path.read_text(encoding="utf-8")) if t.get("predictions")}


def main() -> int:
    from metro_malin.agent.models import agent_model

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tasks", type=Path, default=TASKS)
    parser.add_argument("--out", type=Path, default=OUTPUT)
    parser.add_argument("--model", help='"provider:model" (default: AGENT_MODEL)')
    args = parser.parse_args()
    setup_logging()
    if "test" in args.tasks.name:
        logger.error("the test set is annotated by hand only: refusing to pre-annotate it")
        return 2
    tasks = json.loads(args.tasks.read_text(encoding="utf-8"))
    model = agent_model(args.model)

    def save(current: list[dict]) -> None:
        args.out.write_text(json.dumps(current, ensure_ascii=False, indent=1), encoding="utf-8")

    counts = preannotate(build_annotator(model), tasks, completed(args.out), model.model_name, save)
    logger.info("Pre-annotation finished", extra={"extra": counts})
    return 0 if counts["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

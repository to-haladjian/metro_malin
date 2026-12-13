"""Compare the extraction approaches on the hand-annotated test set: `python -m metro_malin.nlp.evaluate`.

Gold: the Label Studio export (JSON) of the test project. Approaches:
- `rules`: `nlp.rules.extract`, run here;
- `llm`: the LLM annotator (`nlp.llm`), run here on the test messages (one request each);
- `camembert`: predictions read from a file written by the fine-tuning notebook
  (`[{"id": ..., "annotation": {...}}]`).

Measures, per approach:
- segments: precision, recall, F1 per label and overall; a predicted segment matches a gold one with
  the same label and the same text after normalisation (case, accents, abbreviations);
- impacts, once segments are assembled (`nlp.assemble`): effect, scope and stations, the part the
  graph uses; "placement" ignores the effect;
- message-level choices: accuracy of cause, days and part of day; F1 of the flags;
- latency per message;
with 95% intervals by bootstrap over messages (about 60 messages: the intervals are wide).
"""

import argparse
import json
import logging
import sys
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import numpy as np

from metro_malin.config import PROJECT_ROOT
from metro_malin.linking import normalize
from metro_malin.logging_setup import setup_logging
from metro_malin.nlp.assemble import impacts
from metro_malin.nlp.corpus import ANNOTATION_DIR
from metro_malin.nlp.label_studio import from_result
from metro_malin.nlp.schema import ANCHORS, Annotation
from metro_malin.tracking import flatten, log_file, log_metrics, log_params, tracked_run

logger = logging.getLogger(__name__)

REPORT_PATH = PROJECT_ROOT / "reports" / "nlp_evaluation.json"
GOLD_PATH = ANNOTATION_DIR / "test_annotated.json"
BOOTSTRAP_SAMPLES = 2000
CHOICES = ("cause", "days", "part_of_day")


def load_gold(path: Path) -> list[dict]:
    """[{id, title, message, annotation}] from a Label Studio JSON export (latest annotation of each
    task; tasks without annotation are skipped)."""
    items = []
    for task in json.loads(path.read_text(encoding="utf-8")):
        done = [a for a in task.get("annotations", []) if not a.get("was_cancelled")]
        if not done:
            continue
        annotation, _ = from_result(done[-1]["result"])
        data = task["data"]
        items.append({"id": data["id"], "title": data.get("title"), "message": data["message"],
                      "annotation": annotation})
    return items


def anchors_without_effect(items: list[dict]) -> list[tuple[str, str, str]]:
    """(task id, label, text) of every anchor segment left without an effect: Label Studio cannot make
    the effect required for anchors only, so the check happens here."""
    return [(item["id"], span.label, span.text) for item in items for span in item["annotation"].spans
            if span.label in ANCHORS and span.effect is None]


def _key(text: str) -> str:
    return normalize(text)


def span_keys(annotation: Annotation) -> Counter:
    return Counter((span.label, _key(span.text)) for span in annotation.spans)


def impact_keys(annotation: Annotation, with_effect: bool = True) -> Counter:
    keys = Counter()
    for impact in impacts(annotation):
        places = tuple(_key(p) if p else "" for p in (impact.start, impact.end, impact.station))
        keys[(impact.effect if with_effect else "", impact.scope, *places)] += 1
    return keys


def _counts(gold: Counter, predicted: Counter) -> tuple[int, int, int]:
    """(true positives, predicted, gold) with multiset matching."""
    return sum((gold & predicted).values()), sum(predicted.values()), sum(gold.values())


def prf(tp: int, predicted: int, gold: int) -> dict:
    precision = tp / predicted if predicted else (1.0 if not gold else 0.0)
    recall = tp / gold if gold else (1.0 if not predicted else 0.0)
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1, "gold": gold, "predicted": predicted}


def per_message(gold: Annotation, predicted: Annotation) -> dict:
    """Counts of one message, summed over messages for micro averages and resampled for intervals."""
    out = {
        "spans": _counts(span_keys(gold), span_keys(predicted)),
        "impacts": _counts(impact_keys(gold), impact_keys(predicted)),
        "placement": _counts(impact_keys(gold, False), impact_keys(predicted, False)),
        "flags": _counts(Counter(gold.flags), Counter(predicted.flags)),
        "labels": {},
    }
    for label in {s.label for s in gold.spans} | {s.label for s in predicted.spans}:
        out["labels"][label] = _counts(Counter(k for k in span_keys(gold).elements() if k[0] == label),
                                       Counter(k for k in span_keys(predicted).elements() if k[0] == label))
    for field in CHOICES:
        out[field] = float(getattr(gold, field) == getattr(predicted, field))
    return out


def _sum(rows: list[dict], key: str) -> tuple[int, int, int]:
    return tuple(int(sum(r[key][i] for r in rows)) for i in range(3))


def summarize(rows: list[dict]) -> dict:
    out = {name: prf(*_sum(rows, name)) for name in ("spans", "impacts", "placement", "flags")}
    labels = sorted({label for r in rows for label in r["labels"]})
    out["per_label"] = {label: prf(*tuple(int(sum(r["labels"].get(label, (0, 0, 0))[i] for r in rows))
                                          for i in range(3))) for label in labels}
    for field in CHOICES:
        out[f"{field}_accuracy"] = float(np.mean([r[field] for r in rows])) if rows else None
    return out


def bootstrap(rows: list[dict], samples: int = BOOTSTRAP_SAMPLES, seed: int = 13) -> dict:
    """95% intervals of the main figures, resampling messages."""
    rng = np.random.default_rng(seed)
    draws: dict[str, list[float]] = {"spans_f1": [], "impacts_f1": [], "placement_f1": [], "cause_accuracy": []}
    for _ in range(samples):
        sample = [rows[i] for i in rng.integers(0, len(rows), len(rows))]
        summary = summarize(sample)
        draws["spans_f1"].append(summary["spans"]["f1"])
        draws["impacts_f1"].append(summary["impacts"]["f1"])
        draws["placement_f1"].append(summary["placement"]["f1"])
        draws["cause_accuracy"].append(summary["cause_accuracy"])
    return {k: [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))] for k, v in draws.items()}


def evaluate_approach(gold: list[dict], predict: Callable[[dict], Annotation | None]) -> dict:
    rows, latencies, failures = [], [], 0
    for item in gold:
        start = time.perf_counter()
        try:
            predicted = predict(item)
        except Exception as exc:  # noqa: BLE001 - a failed prediction counts as an empty annotation
            logger.warning("prediction failed", extra={"extra": {"id": item["id"], "error": type(exc).__name__}})
            predicted = None
        latencies.append((time.perf_counter() - start) * 1000)
        if predicted is None:
            failures += 1
            predicted = Annotation()
        rows.append(per_message(item["annotation"], predicted))
    report = summarize(rows)
    report["ci95"] = bootstrap(rows) if rows else {}
    report["messages"] = len(rows)
    report["failed"] = failures
    report["latency_ms"] = {"median": float(np.median(latencies)), "p95": float(np.percentile(latencies, 95))}
    return report


def camembert_predictions(path: Path) -> dict[str, Annotation]:
    return {row["id"]: Annotation(**row["annotation"]) for row in json.loads(path.read_text(encoding="utf-8"))}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--gold", type=Path, default=GOLD_PATH, help="Label Studio export of the test set")
    parser.add_argument("--approaches", nargs="+", default=["rules", "llm"], choices=["rules", "llm", "camembert"])
    parser.add_argument("--camembert", type=Path, help="predictions file of the fine-tuning notebook")
    parser.add_argument("--out", type=Path, default=REPORT_PATH)
    args = parser.parse_args()
    setup_logging()
    if not args.gold.exists():
        logger.error(f"no gold annotations at {args.gold}: export the test project from Label Studio (JSON)")
        return 1
    gold = load_gold(args.gold)
    missing = anchors_without_effect(gold)
    if missing:
        for task_id, label, text in missing:
            logger.error("anchor without an effect", extra={"extra": {"id": task_id, "label": label, "text": text}})
        logger.error(f"{len(missing)} anchor(s) without an effect: complete them in Label Studio and export again")
        return 3

    predictors: dict[str, Callable[[dict], Annotation | None]] = {}
    if "rules" in args.approaches:
        from metro_malin.nlp.rules import extract

        predictors["rules"] = lambda item: extract(item["message"])
    if "llm" in args.approaches:
        from metro_malin.agent.models import agent_model
        from metro_malin.nlp.llm import annotate, build_annotator

        annotator = build_annotator(agent_model())
        predictors["llm"] = lambda item: annotate(annotator, item["title"], item["message"])
    if "camembert" in args.approaches:
        if not args.camembert:
            logger.error("--camembert predictions file needed for the camembert approach")
            return 2
        predictions = camembert_predictions(args.camembert)
        predictors["camembert"] = lambda item: predictions.get(item["id"])

    with tracked_run("nlp-evaluation", f"{', '.join(predictors)} on {len(gold)} messages"):
        log_params({"approaches": list(predictors), "messages": len(gold)})
        report = {"gold": str(args.gold.name), "messages": len(gold),
                  "approaches": {name: evaluate_approach(gold, predict) for name, predict in predictors.items()}}
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        log_metrics(flatten(report["approaches"]))
        log_file(args.out)
    for name, result in report["approaches"].items():
        logger.info("approach evaluated", extra={"extra": {
            "approach": name, "spans_f1": round(result["spans"]["f1"], 3),
            "impacts_f1": round(result["impacts"]["f1"], 3), "cause_accuracy": result["cause_accuracy"]}})
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Annotation corpus: distinct traffic messages, grouped by template, split into train and test.

`python -m metro_malin.nlp.corpus` reads the collected messages from the database and writes
`data/annotation/`:

| file             | content                                                        | versioned |
|------------------|----------------------------------------------------------------|-----------|
| split.csv        | message id, split, stratum, template id                        | yes       |
| test_tasks.json  | Label Studio tasks of the test set (hand annotation only)      | no        |
| train_tasks.json | Label Studio tasks of the training set (LLM pre-annotation)    | no        |

Many messages come from the same template and differ only by a date or a station name
("Le 6 janvier à partir de 22:00, le trafic sera interrompu..."). A template is assigned as a
whole to train or to test, otherwise an approach that memorised it would be rewarded on test.

The test set is drawn once and then frozen: the command refuses to overwrite `split.csv`,
since the rules and prompts are developed after it on the training set only.
"""

import argparse
import hashlib
import json
import logging
import random
import re
import sys
from collections.abc import Iterable
from pathlib import Path

import pandas as pd
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from metro_malin.collect.store import Disruption
from metro_malin.config import DATA_DIR

logger = logging.getLogger(__name__)

ANNOTATION_DIR = DATA_DIR / "annotation"

# Strata used for quotas. "rail" groups RER (RapidTransit) and Transilien (LocalTrain).
_STRATUM_BY_MODE = {"Metro": "metro", "RapidTransit": "rail", "LocalTrain": "rail", "Tramway": "tram", "Bus": "bus"}

# Test set: rail modes only (the routing scope), hand-annotated. Training set: every mode,
# with bus capped so that it does not drown the rail phrasing.
TEST_QUOTA = {"metro": 25, "rail": 25, "tram": 10}
TRAIN_QUOTA = {"metro": 40, "rail": 34, "tram": 10, "bus": 56}
MAX_PER_TEMPLATE = {"test": 2, "train": 3}

_MONTHS = "janvier|février|fevrier|mars|avril|mai|juin|juillet|août|aout|septembre|octobre|novembre|décembre|decembre"
_WEEKDAYS = "lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche"
_TIME = re.compile(r"\b\d{1,2}\s?[h:]\s?\d{0,2}\b")
_NUMBER = re.compile(r"\b\d+(?:er)?\b")
_CALENDAR_WORD = re.compile(rf"\b(?:{_MONTHS}|{_WEEKDAYS})\b", re.IGNORECASE)
# A proper name: capitalised tokens joined by spaces, hyphens, slashes or small connectors
# ("Gare de l'Est", "Asnières - Gennevilliers - Les Courtilles", "Versailles Château / St-Quentin").
_UPPER = "A-ZÀ-ÖØ-Þ"
_NAME_TOKEN = rf"(?:[ld]['’])?[{_UPPER}][\w.'’-]*"
_CONNECTOR = r"(?:de|du|des|la|le|les|en|sur|sous|aux?)"
_NAME = re.compile(rf"{_NAME_TOKEN}(?:(?:\s*[-–/]\s*|\s+)(?:{_CONNECTOR}\s+)*{_NAME_TOKEN})*")
_REPEATED_MASK = re.compile(r"(<[dnt]>)(?:[\s,]*\1)+")
_SPACES = re.compile(r"\s+")

# Effect family read from PRIM's short label ("Trafic interrompu", "Train stationne"...), used
# only to balance the draw: without it, "train stationne" (half of the metro messages) would
# crowd out interruptions, the effect that matters most for routing. Order matters: the first
# match wins ("Reprise progressive / trafic reste perturbé" is a resumption).
_EFFECT_HINTS = [
    ("interrupted", re.compile(r"interromp")),
    ("not_served", re.compile(r"desservi|marque")),
    ("train_held", re.compile(r"stationn")),
    ("resuming", re.compile(r"repri|reprend")),
    ("slowed", re.compile(r"vitesse|ralenti")),
    ("reduced_service", re.compile(r"allég|moins de trains|supprim")),
    ("disrupted", re.compile(r"perturb")),
]


def normalize_text(text: object) -> str:
    """Typographic apostrophes and whitespace unified, so that copies of a message compare equal.

    A missing message (None, or NaN once in a DataFrame) gives an empty string.
    """
    if not isinstance(text, str):
        return ""
    return _SPACES.sub(" ", text.replace("’", "'").replace(" ", " ")).strip()


def template_key(message: str) -> str:
    """The message with times, numbers, dates and proper names masked, lowercased.

    Two messages with the same key differ only by those values. The proper-name mask is a
    heuristic (capitalised words), so sentence-initial words are masked too; that is harmless
    because it is applied the same way to every message.
    """
    text = normalize_text(message)
    text = _TIME.sub("<t>", text)
    text = _NUMBER.sub("<d>", text)
    text = _CALENDAR_WORD.sub("<d>", text)
    text = _NAME.sub("<n>", text)
    text = _REPEATED_MASK.sub(r"\1", text.lower())
    return _SPACES.sub(" ", text).strip()


def template_id(key: str) -> str:
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]


def effect_hint(short_message: object, title: object) -> str:
    """Effect family from PRIM's short label, else from the title; "other" when neither says."""
    text = f"{normalize_text(short_message)} {normalize_text(title)}".lower()
    return next((name for name, pattern in _EFFECT_HINTS if pattern.search(text)), "other")


def stratum(modes: Iterable[str]) -> str:
    """One stratum per message; a message spanning several strata (rare) is set aside."""
    strata = {_STRATUM_BY_MODE.get(mode, "other") for mode in modes}
    return strata.pop() if len(strata) == 1 else "other"


def load_messages(engine: Engine) -> pd.DataFrame:
    """Every collected disruption, one row per PRIM id."""
    with Session(engine) as session:
        rows = session.scalars(select(Disruption)).all()
    return pd.DataFrame(
        {
            "id": row.id,
            "title": row.title,
            "short_message": row.short_message,
            "message": row.message,
            "cause": row.cause,
            "severity": row.severity,
            "modes": sorted({line.get("mode") for line in row.impacted_lines or [] if line.get("mode")}),
            "lines": sorted({line.get("short_name") or line.get("name") for line in row.impacted_lines or []} - {None}),
            "first_seen_at": row.first_seen_at,
        }
        for row in rows
    )


def prepare(messages: pd.DataFrame) -> pd.DataFrame:
    """Distinct (title, message) pairs with their stratum, template and effect hint.

    PRIM republishes the same text under new ids; the earliest sighting is kept, since its
    date is the one used to complete the year of dates written without one.
    """
    df = messages.assign(title=messages["title"].map(normalize_text), message=messages["message"].map(normalize_text))
    df = df[df["message"] != ""]
    df = df.sort_values(["first_seen_at", "id"])
    n_ids = df.groupby(["title", "message"])["id"].transform("size")
    df = df.assign(n_ids=n_ids).drop_duplicates(["title", "message"], keep="first")
    short = df["short_message"] if "short_message" in df else pd.Series(None, index=df.index)
    df = df.assign(
        stratum=df["modes"].map(stratum),
        template_key=df["message"].map(template_key),
        effect_hint=[effect_hint(sm, title) for sm, title in zip(short, df["title"])],
    )
    df["template"] = df["template_key"].map(template_id)
    return df.reset_index(drop=True)


def _draw(pool: pd.DataFrame, quota: int, max_per_template: int, rng: random.Random) -> list[str]:
    """Up to `quota` message ids: templates are taken in turn from each effect family, in random
    order within a family, so that rare effects and varied templates come first."""
    ids_by_template = {template: sorted(ids) for template, ids in pool.groupby("template")["id"]}
    families: dict[str, list[str]] = {}
    for template, hint in pool.groupby("template")["effect_hint"].first().items():
        families.setdefault(hint, []).append(template)
    queues = [families[hint] for hint in sorted(families)]
    for queue in queues:
        rng.shuffle(queue)
    rng.shuffle(queues)

    chosen: list[str] = []
    while len(chosen) < quota and any(queues):
        for queue in queues:
            if queue and len(chosen) < quota:
                ids = ids_by_template[queue.pop()]
                rng.shuffle(ids)
                chosen.extend(ids[: min(max_per_template, quota - len(chosen))])
    return chosen


def split_corpus(
    corpus: pd.DataFrame,
    *,
    test_quota: dict[str, int] = TEST_QUOTA,
    train_quota: dict[str, int] = TRAIN_QUOTA,
    max_per_template: dict[str, int] = MAX_PER_TEMPLATE,
    seed: int = 13,
) -> pd.DataFrame:
    """Add a `split` column: "test", "train" or None (not sampled).

    Test is drawn first; every template that has a test message is then excluded from train.
    """
    rng = random.Random(seed)
    corpus = corpus.assign(split=None)
    for name, quota in test_quota.items():
        pool = corpus[corpus["stratum"] == name]
        corpus.loc[corpus["id"].isin(_draw(pool, quota, max_per_template["test"], rng)), "split"] = "test"

    test_templates = set(corpus.loc[corpus["split"] == "test", "template"])
    for name, quota in train_quota.items():
        pool = corpus[(corpus["stratum"] == name) & ~corpus["template"].isin(test_templates)]
        corpus.loc[corpus["id"].isin(_draw(pool, quota, max_per_template["train"], rng)), "split"] = "train"
    return corpus


def to_label_studio(corpus: pd.DataFrame) -> list[dict]:
    """Label Studio import format: one task per message, the fields under `data`."""
    return [
        {
            "data": {
                "id": row.id,
                "title": row.title,
                "message": row.message,
                "stratum": row.stratum,
                "lines": list(row.lines),
                "first_seen_at": pd.Timestamp(row.first_seen_at).isoformat(),
                "template": row.template,
            }
        }
        for row in corpus.sort_values(["stratum", "id"]).itertuples()
    ]


def split_summary(corpus: pd.DataFrame) -> dict:
    sampled = corpus[corpus["split"].notna()]
    return {
        "distinct_messages": len(corpus),
        "templates": int(corpus["template"].nunique()),
        "by_split_and_stratum": {
            split: group["stratum"].value_counts().to_dict() for split, group in sampled.groupby("split")
        },
        "templates_in_both_splits": len(
            set(sampled.loc[sampled["split"] == "test", "template"])
            & set(sampled.loc[sampled["split"] == "train", "template"])
        ),
    }


def write_split(corpus: pd.DataFrame, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    sampled = corpus[corpus["split"].notna()]
    sampled[["id", "split", "stratum", "template"]].sort_values(["split", "stratum", "id"]).to_csv(
        out_dir / "split.csv", index=False
    )
    for split in ("test", "train"):
        tasks = to_label_studio(sampled[sampled["split"] == split])
        (out_dir / f"{split}_tasks.json").write_text(json.dumps(tasks, ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> int:
    from metro_malin.collect.store import make_engine
    from metro_malin.config import MissingSettingError, require_env
    from metro_malin.logging_setup import setup_logging

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ANNOTATION_DIR)
    parser.add_argument("--seed", type=int, default=13)
    args = parser.parse_args()
    setup_logging()

    if (args.out / "split.csv").exists():
        logger.error(f"{args.out / 'split.csv'} exists: the test set is frozen. Delete it only to start over.")
        return 1
    try:
        engine = make_engine(require_env("DATABASE_URL"))
    except (MissingSettingError, ValueError) as exc:
        logger.error(str(exc))
        return 2

    corpus = split_corpus(prepare(load_messages(engine)), seed=args.seed)
    write_split(corpus, args.out)
    logger.info("Annotation corpus written", extra={"extra": split_summary(corpus)})
    return 0


if __name__ == "__main__":
    sys.exit(main())

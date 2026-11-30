"""Save a real PRIM response as a test fixture, trimmed to a few disruptions.

- The full response goes to `data/raw/prim_disruptions_<timestamp>.json` (not versioned).
- A trimmed version (N disruptions, metro first, and the lines that reference them) goes to
  `tests/fixtures/disruptions_real.json`; the parsing tests pick it up automatically.
- The script prints the observed structure, to compare with the format expected in `prim.py`.
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from metro_malin.collect.prim import fetch_disruptions, parse_disruptions
from metro_malin.config import MissingSettingError, require_env

ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw"
FIXTURE = ROOT / "tests" / "fixtures" / "disruptions_real.json"


def trim_payload(payload: dict, keep: int) -> dict:
    """Keep `keep` disruptions (metro first) and only the lines that reference them."""
    lines = payload.get("lines") or []
    metro_ids = {
        d_id
        for line in lines if str(line.get("mode", "")).lower() == "metro"
        for obj in line.get("impactedObjects", [])
        for d_id in obj.get("disruptionIds", [])
    }
    disruptions = sorted(payload.get("disruptions", []), key=lambda d: d.get("id") not in metro_ids)[:keep]
    kept = {d.get("id") for d in disruptions}
    trimmed_lines = []
    for line in lines:
        objects = [
            {**obj, "disruptionIds": [i for i in obj.get("disruptionIds", []) if i in kept]}
            for obj in line.get("impactedObjects", [])
        ]
        objects = [obj for obj in objects if obj["disruptionIds"]]
        if objects:
            trimmed_lines.append({**line, "impactedObjects": objects})
    return {**{k: v for k, v in payload.items() if k not in ("disruptions", "lines")},
            "disruptions": disruptions, "lines": trimmed_lines}


def describe(payload: dict) -> None:
    print("Root keys:", sorted(payload))
    for key in ("disruptions", "lines"):
        items = payload.get(key) or []
        print(f"{key}: {len(items)} items; keys of the first: {sorted(items[0]) if items else '-'}")
    lines = payload.get("lines") or []
    objs = [o for line in lines for o in line.get("impactedObjects", [])]
    if objs:
        print("impactedObjects: keys of the first:", sorted(objs[0]))
    modes: dict[str, int] = {}
    for line in lines:
        modes[str(line.get("mode"))] = modes.get(str(line.get("mode")), 0) + 1
    print("Affected lines by mode:", modes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", type=int, default=15, help="number of disruptions kept in the fixture")
    args = parser.parse_args()
    try:
        api_key = require_env("PRIM_API_KEY")
    except MissingSettingError as exc:
        print(exc, file=sys.stderr)
        return 2

    payload = fetch_disruptions(api_key)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    raw_path = RAW_DIR / f"prim_disruptions_{datetime.now():%Y%m%dT%H%M%S}.json"
    raw_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    describe(payload)

    trimmed = trim_payload(payload, args.keep)
    FIXTURE.write_text(json.dumps(trimmed, ensure_ascii=False, indent=1), encoding="utf-8")
    records = parse_disruptions(trimmed)
    with_lines = sum(1 for r in records if r.impacted_lines)
    print(f"\nFull response: {raw_path}")
    print(f"Fixture: {FIXTURE} ({len(records)} disruptions, {with_lines} linked to at least one line)")
    if records and with_lines == 0:
        print("WARNING: no disruption is linked to a line; the format differs from the expected one.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

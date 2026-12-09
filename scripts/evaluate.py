"""Reproducible one-command evaluation: generic baseline vs verified pipeline.

Usage:
    python scripts/evaluate.py [--no-injection]

Writes eval/runs.jsonl and prints a comparison. The script uses the same
pipeline as the web UI and records COBOL/input hashes, runtime mode, prompts
and repair attempts in runs/<id>/.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DEMO_STEP_DELAY_MS", "0")

from app.config import SAMPLE_DIR, settings  # noqa: E402
from app.pipeline import run_pipeline  # noqa: E402
from app.store import store  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-injection", action="store_true", help="Skip the explicit banker's-rounding fault injection.")
    parser.add_argument("--keep", action="store_true", help="Keep the generated run directory.")
    args = parser.parse_args()

    run_id = f"eval_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}"
    state = store.create(
        run_id,
        (SAMPLE_DIR / "interest_tax.cob").read_bytes(),
        (SAMPLE_DIR / "sample_input.dat").read_bytes(),
        "interest_tax.cob",
        "sample_input.dat",
    )
    state["config"]["inject_mismatch"] = not args.no_injection
    store.save(state)
    print(f"run: {run_id}")
    print(f"model: {settings.gemini_model} ({'live' if settings.gemini_live else 'offline fixture cache'})")
    run_pipeline(run_id)
    final = store.get(run_id)
    if not final:
        print("run vanished", file=sys.stderr)
        return 2
    if final["status"] != "complete":
        print(f"FAILED: {final.get('error')}", file=sys.stderr)
        return 1

    baseline = final.get("baseline") or {}
    verified = final["comparison"]["summary"]
    print("\n=== baseline prompt ===")
    if baseline.get("summary"):
        print(f"records matched : {baseline['summary']['records_matched']}/{baseline['summary']['records_compared']}")
        print(f"field pass rate : {baseline['summary']['field_pass_rate']}%")
        print(f"verdict         : {baseline['verdict']}")
    else:
        print(baseline.get("error", "unavailable"))
    print("\n=== verified pipeline ===")
    print(f"records matched : {verified['records_matched']}/{verified['records_compared']}")
    print(f"field pass rate : {verified['field_pass_rate']}%")
    print(f"repair cycles   : {final['overall']['repair_cycles']}")
    print(f"runtime         : {final['runtime'].get('label')}")
    print(f"functions       : {final['overall']['verified']} verified, {final['overall']['failed']} failed, {final['overall']['untested']} untested")
    for item in final["verdicts"]:
        print(f"  - {item['name']:<28} {item['verdict']}")
    print(f"\nartifacts: {store.directory(run_id)}")
    print("eval log : eval/runs.jsonl")
    if not args.keep:
        print("(run directory retained for audit; use --keep to suppress this note)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

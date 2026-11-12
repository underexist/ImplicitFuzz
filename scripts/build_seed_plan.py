#!/usr/bin/env python3
"""Build and preflight one fact-backed SeedPlan."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from implicitfuzz.feedback.assemble import assemble_progs
from implicitfuzz.feedback.preflight import validate_assembled_pair, validate_seed_plan
from implicitfuzz.feedback.seed_planner import SeedPlanError, build_seed_plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True, help="SQLite evidence database")
    parser.add_argument("--candidate", required=True, help="candidate JSON")
    args = parser.parse_args(argv)

    candidate = json.loads(Path(args.candidate).read_text())
    conn = sqlite3.connect(args.db)
    try:
        plan = build_seed_plan(conn, candidate)
        plan_check = validate_seed_plan(plan)
        assembly = assemble_progs(plan) if plan_check["passed"] else None
        pair_check = validate_assembled_pair(assembly or {})
        result = {
            "plan": plan.to_dict(),
            "plan_preflight": plan_check,
            "assembly_preflight": pair_check,
            "assembly": assembly,
        }
    except SeedPlanError as exc:
        print(json.dumps({"status": "unplanned", "reason": str(exc)}))
        return 2
    finally:
        conn.close()
    print(json.dumps(result, sort_keys=True))
    return 0 if plan_check["passed"] and pair_check["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

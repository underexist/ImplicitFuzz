#!/usr/bin/env python3
"""Evaluate registration-count variants from the fact-backed seed planner.

The static phase expands each renderable gate seed over a small deterministic
count sweep.  The optional execution phase runs only the selected gate seeds,
so coverage cost is explicit instead of silently repeating identical programs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src"))

from implicitfuzz.feedback.assemble import assemble_progs  # noqa: E402
from implicitfuzz.feedback.batch_eval import build_batch_candidates  # noqa: E402
from implicitfuzz.feedback.preflight import (  # noqa: E402
    validate_assembled_pair,
    validate_seed_plan,
)
from implicitfuzz.feedback.seed_planner import (  # noqa: E402
    SeedPlanError,
    build_seed_plan,
)
from implicitfuzz.feedback.update import (  # noqa: E402
    classify_execution,
    feedback_score,
    update_confidence,
)


def _program_key(assembly: dict) -> str:
    raw = assembly["pos"] + "\n---NEG---\n" + assembly["neg"]
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _candidate_for(row: dict, count: int) -> dict:
    if row["template_family"] == "fixed_file":
        return {
            "field_ref": "io_ring_ctx.nr_user_files",
            "relation": "fd < nr_user_files",
            "operation": "READ",
            "target_function": "io_file_get_fixed",
        }
    return {
        "field_ref": "io_ring_ctx.nr_user_bufs",
        "relation": "buf_index < nr_user_bufs",
        "operation": "READ_FIXED",
        "target_function": "io_prep_rw",
    }


def build_parameterized_rows(
    conn: sqlite3.Connection,
    counts: tuple[int, ...] = (1, 2, 4),
    gate_ids: set[int] | None = None,
) -> list[dict]:
    base_rows = build_batch_candidates(conn)
    rows: list[dict] = []
    for base in base_rows:
        if base.get("status") != "renderable":
            continue
        if gate_ids is not None and base["gate_seed_id"] not in gate_ids:
            continue
        for count in counts:
            candidate = _candidate_for(base, count)
            candidate.update(
                gate_seed_id=base["gate_seed_id"],
                candidate_id=f"{base['candidate_id']}_n{count}",
                register_count=count,
            )
            item = {
                "gate_seed_id": base["gate_seed_id"],
                "candidate_id": candidate["candidate_id"],
                "gate_function": base["gate_function"],
                "branch_instruction_id": base["branch_instruction_id"],
                "template_family": base["template_family"],
                "register_count": count,
            }
            try:
                plan = build_seed_plan(conn, candidate)
                plan_check = validate_seed_plan(plan)
                assembly = assemble_progs(plan) if plan_check["passed"] else None
                pair_check = validate_assembled_pair(assembly or {})
                if not plan_check["passed"]:
                    item.update(
                        status="preflight_rejected",
                        reason="plan_preflight_failed",
                        failed=plan_check["failed"],
                    )
                elif not pair_check["passed"]:
                    item.update(status="preflight_rejected", reason=pair_check["reason"])
                else:
                    item.update(
                        status="renderable",
                        target_field=plan.target_field,
                        writer_functions=list(plan.writer_functions),
                        evidence_refs=plan.evidence_refs,
                        parameter_variant=plan.parameter_variant,
                        action_graph=plan.action_graph,
                        constraint=plan.constraint,
                        semantic_signature=plan.semantic_signature,
                        difference=pair_check["difference"],
                        program_reuse_key=_program_key(assembly),
                        assembly=assembly,
                    )
            except SeedPlanError as exc:
                item.update(status="unplanned", reason=str(exc))
            rows.append(item)
    return rows


def summarize_static(rows: list[dict]) -> dict:
    renderable = [row for row in rows if row.get("status") == "renderable"]
    by_family = {}
    for family in sorted({row["template_family"] for row in renderable}):
        subset = [row for row in renderable if row["template_family"] == family]
        by_family[family] = {
            "variants": len(subset),
            "gate_seeds": len({row["gate_seed_id"] for row in subset}),
            "register_counts": sorted({row["register_count"] for row in subset}),
            "program_reuse_keys": len({row["program_reuse_key"] for row in subset}),
            "semantic_signatures": len({row["semantic_signature"] for row in subset}),
        }
    return {
        "total_variants": len(rows),
        "renderable": len(renderable),
        "rejected": len(rows) - len(renderable),
        "unique_program_reuse_keys": len(
            {row["program_reuse_key"] for row in renderable}
        ),
        "unique_semantic_signatures": len(
            {row["semantic_signature"] for row in renderable}
        ),
        "by_family": by_family,
        "rejection_reasons": dict(
            Counter(row.get("reason", "unknown") for row in rows if row.get("status") != "renderable")
        ),
    }


def run_execution(rows: list[dict], executor, repeats: int) -> list[dict]:
    results = []
    for row in rows:
        if row.get("status") != "renderable":
            continue
        assembly = row["assembly"]
        signal = "io_read" if row["template_family"] == "fixed_file" else "io_prep_rw"
        for repeat in range(1, repeats + 1):
            pos, neg = executor(assembly["pos"], assembly["neg"], signal)
            outcome, failure_reason = classify_execution(pos, neg)
            final, reason = update_confidence("high", outcome)
            results.append(
                {
                    "gate_seed_id": row["gate_seed_id"],
                    "candidate_id": row["candidate_id"],
                    "template_family": row["template_family"],
                    "register_count": row["register_count"],
                    "program_reuse_key": row["program_reuse_key"],
                    "semantic_signature": row["semantic_signature"],
                    "repeat_index": repeat,
                    "pos_coverage": pos,
                    "neg_coverage": neg,
                    "execution_status": outcome,
                    "failure_reason": failure_reason,
                    "feedback_score": feedback_score(outcome),
                    "final_confidence": final,
                    "reason": reason,
                    "evidence_refs": row["evidence_refs"],
                }
            )
    return results


def summarize_execution(rows: list[dict]) -> dict:
    return {
        "executed_rows": len(rows),
        "verified": sum(row["execution_status"] == "verified" for row in rows),
        "contradicted": sum(row["execution_status"] == "contradicted" for row in rows),
        "undecidable": sum(row["execution_status"] == "undecidable" for row in rows),
        "by_family": {
            family: {
                "rows": len([row for row in rows if row["template_family"] == family]),
                "register_counts": sorted(
                    {row["register_count"] for row in rows if row["template_family"] == family}
                ),
                "verified": sum(
                    row["execution_status"] == "verified"
                    for row in rows
                    if row["template_family"] == family
                ),
                "program_reuse_keys": len(
                    {
                        row["program_reuse_key"]
                        for row in rows
                        if row["template_family"] == family
                    }
                ),
                "semantic_signatures": len(
                    {
                        row["semantic_signature"]
                        for row in rows
                        if row["template_family"] == family
                    }
                ),
            }
            for family in sorted({row["template_family"] for row in rows})
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--counts", default="1,2,4")
    parser.add_argument("--execute-gate-ids", default="")
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args()

    counts = tuple(int(value) for value in args.counts.split(",") if value)
    execute_ids = {
        int(value) for value in args.execute_gate_ids.split(",") if value
    } or None
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    rows = build_parameterized_rows(conn, counts=counts)
    execution_rows = []
    if execute_ids is not None:
        selected = [row for row in rows if row["gate_seed_id"] in execute_ids]
        from run_feedback_loop import make_executor

        execution_rows = run_execution(selected, make_executor(), args.repeats)
    result = {
        "static": summarize_static(rows),
        "execution": summarize_execution(execution_rows),
        "rows": rows,
        "execution_rows": execution_rows,
    }
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, sort_keys=True))
    print(json.dumps({"static": result["static"], "execution": result["execution"]}, indent=2, sort_keys=True))
    print(f"wrote {output}", file=sys.stderr)


if __name__ == "__main__":
    main()

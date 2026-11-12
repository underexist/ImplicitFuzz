#!/usr/bin/env python3
"""Execute renderable batch rows repeatedly and summarize stability."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src"))

from implicitfuzz.feedback.assemble import assemble_progs
from implicitfuzz.feedback.batch_eval import build_batch_candidates, summarize_batch
from implicitfuzz.feedback.loop import run_loop
from implicitfuzz.feedback.seed_planner import build_seed_plan
from implicitfuzz.feedback.update import classify_outcome, update_confidence


def _program_key(assembly):
    raw = assembly["pos"] + "\n---NEG---\n" + assembly["neg"]
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def run_batch_feedback(rows, executor, kernel_identity, repeats=1):
    results = []
    for row in rows:
        if row.get("status") != "renderable":
            continue
        # Reconstruct a candidate from the batch row and use the same stable
        # v1 template semantics. The batch row itself remains the audit unit.
        if row["template_family"] == "fixed_file":
            candidate = {
                "field_ref": "io_ring_ctx.nr_user_files",
                "relation": "fd < nr_user_files",
                "operation": "READ",
                "target_function": "io_file_get_fixed",
                "gate_seed_id": row["gate_seed_id"],
                "static_confidence": "high",
            }
        else:
            candidate = {
                "field_ref": "io_ring_ctx.nr_user_bufs",
                "relation": "buf_index < nr_user_bufs",
                "operation": "READ_FIXED",
                "target_function": "io_prep_rw",
                "gate_seed_id": row["gate_seed_id"],
                "static_confidence": "high",
            }
        # The batch row already passed planning and preflight; use a minimal
        # synthetic plan solely to render the family-specific pair here.
        from implicitfuzz.feedback.seed_plan import SeedPlan
        plan = SeedPlan(
            seed_id=row["candidate_id"], target_field=row["target_field"],
            template_family=row["template_family"], relation="<",
            target_function=candidate["target_function"], signal_function=("io_read" if row["template_family"] == "fixed_file" else "io_prep_rw"),
            writer_functions=tuple(row["writer_functions"]), prefix=(), probe="syz_io_uring_submit",
            satisfy_values={"x": 1}, violate_values={"x": 5}, object_bindings=(),
            evidence_refs=row["evidence_refs"], perturbation={"kind": "batch_replay"},
        )
        assembly = assemble_progs(plan)
        key = _program_key(assembly)
        for repeat in range(1, repeats + 1):
            pos, neg = executor(assembly["pos"], assembly["neg"], plan.signal_function)
            outcome = classify_outcome(pos, neg)
            final, reason = update_confidence("high", outcome)
            results.append({
                "gate_seed_id": row["gate_seed_id"],
                "candidate_id": row["candidate_id"],
                "gate_function": row["gate_function"],
                "branch_instruction_id": row["branch_instruction_id"],
                "template_family": row["template_family"],
                "program_reuse_key": key,
                "repeat_index": repeat,
                "pos_coverage": pos,
                "neg_coverage": neg,
                "execution_status": outcome,
                "final_confidence": final,
                "reason": reason,
                "evidence_refs": row["evidence_refs"],
            })
    return results


def summarize_execution(rows):
    groups = {}
    for family in sorted({r["template_family"] for r in rows}):
        subset = [r for r in rows if r["template_family"] == family]
        groups[family] = {
            "rows": len(subset),
            "gate_seeds": len({r["gate_seed_id"] for r in subset}),
            "repeats": len({r["repeat_index"] for r in subset}),
            "verified": sum(r["execution_status"] == "verified" for r in subset),
            "contradicted": sum(r["execution_status"] == "contradicted" for r in subset),
            "undecidable": sum(r["execution_status"] == "undecidable" for r in subset),
            "program_reuse_keys": len({r["program_reuse_key"] for r in subset}),
        }
    return {
        "executed_rows": len(rows),
        "gate_seeds": len({r["gate_seed_id"] for r in rows}),
        "verified": sum(r["execution_status"] == "verified" for r in rows),
        "contradicted": sum(r["execution_status"] == "contradicted" for r in rows),
        "undecidable": sum(r["execution_status"] == "undecidable" for r in rows),
        "by_family": groups,
    }


def main():
    from run_feedback_loop import make_executor, _kernel_identity
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()
    payload = json.load(open(args.batch))
    rows = run_batch_feedback(payload["rows"], make_executor(), _kernel_identity(), args.repeats)
    result = {"summary": summarize_execution(rows), "rows": rows}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=2, sort_keys=True))
    print(json.dumps(result["summary"], indent=2, sort_keys=True))
    print(f"wrote {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()

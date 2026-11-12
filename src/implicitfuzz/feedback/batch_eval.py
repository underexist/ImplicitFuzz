"""Batch static evaluation of fact-backed semantic candidates."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from typing import Any

from implicitfuzz.feedback.assemble import assemble_progs
from implicitfuzz.feedback.preflight import validate_assembled_pair, validate_seed_plan
from implicitfuzz.feedback.seed_planner import SeedPlanError, build_seed_plan
from implicitfuzz.feedback.unsupported import diagnose_unsupported


_FAMILY_INPUTS = {
    "sym:io_ring_ctx.nr_user_files": {
        "field_ref": "io_ring_ctx.nr_user_files",
        "relation": "fd < nr_user_files",
        "operation": "READ",
        "target_function": "io_file_get_fixed",
    },
    "sym:io_ring_ctx.nr_user_bufs": {
        "field_ref": "io_ring_ctx.nr_user_bufs",
        "relation": "buf_index < nr_user_bufs",
        "operation": "READ_FIXED",
        "target_function": "io_prep_rw",
    },
}


def _known_field(gated_field_keys_json: str | None) -> dict[str, Any] | None:
    try:
        keys = json.loads(gated_field_keys_json or "[]")
    except (TypeError, json.JSONDecodeError):
        return None
    for item in keys:
        spec = _FAMILY_INPUTS.get(item.get("key")) if isinstance(item, dict) else None
        if spec:
            return dict(spec)
    return None


def _gate_rows(conn: sqlite3.Connection, limit: int | None = None):
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(gate_seed_candidate)")
    }
    predicate_column = "predicate_summary" if "predicate_summary" in columns else "''"
    query = (
        "SELECT id, function, bc_unit, branch_instruction_id, "
        f"{predicate_column} AS predicate_summary, gated_field_keys_json "
        "FROM gate_seed_candidate ORDER BY id"
    )
    if limit is not None:
        query += " LIMIT ?"
        return conn.execute(query, (limit,)).fetchall()
    return conn.execute(query).fetchall()


def build_batch_candidates(conn: sqlite3.Connection, limit: int | None = None) -> list[dict[str, Any]]:
    """Plan every gate seed, preserving one result row per gate seed."""
    conn.row_factory = sqlite3.Row
    results: list[dict[str, Any]] = []
    for gate in _gate_rows(conn, limit):
        candidate = _known_field(gate["gated_field_keys_json"])
        base = {
            "gate_seed_id": gate["id"],
            "gate_function": gate["function"],
            "gate_bc_unit": gate["bc_unit"],
            "branch_instruction_id": gate["branch_instruction_id"],
            "candidate_id": f"gate_seed_{gate['id']}",
        }
        if candidate is None:
            diagnosis = diagnose_unsupported(conn, gate)
            base.update(
                status="unplanned",
                reason="unsupported_template_candidate",
                unsupported_reason=diagnosis["reason"],
                capability=diagnosis.get("capability"),
                diagnosis=diagnosis,
            )
            results.append(base)
            continue
        candidate.update(base)
        try:
            plan = build_seed_plan(conn, candidate)
            plan_check = validate_seed_plan(plan)
            assembly = assemble_progs(plan) if plan_check["passed"] else None
            pair_check = validate_assembled_pair(assembly or {})
            if not plan_check["passed"]:
                base.update(
                    status="preflight_rejected",
                    reason="plan_preflight_failed",
                    failed=plan_check["failed"],
                )
            elif not pair_check["passed"]:
                base.update(
                    status="preflight_rejected",
                    reason=pair_check["reason"],
                )
            else:
                base.update(
                    status="renderable",
                    template_family=plan.template_family,
                    template_version=assembly["template_version"],
                    target_field=plan.target_field,
                    writer_functions=list(plan.writer_functions),
                    evidence_refs=plan.evidence_refs,
                    assembly_preflight=True,
                )
        except SeedPlanError as exc:
            base.update(status="unplanned", reason=str(exc))
        results.append(base)
    return results


def summarize_batch(rows: list[dict[str, Any]]) -> dict[str, Any]:
    family = Counter(
        row["template_family"] for row in rows if row.get("status") == "renderable"
    )
    reasons = Counter(
        row.get("reason", "unknown") for row in rows if row.get("status") != "renderable"
    )
    return {
        "total": len(rows),
        "renderable": sum(row.get("status") == "renderable" for row in rows),
        "unplanned": sum(row.get("status") == "unplanned" for row in rows),
        "preflight_rejected": sum(row.get("status") == "preflight_rejected" for row in rows),
        "assembly_preflight_pass": sum(row.get("assembly_preflight") is True for row in rows),
        "by_family": dict(sorted(family.items())),
        "reasons": dict(sorted(reasons.items())),
        "unsupported_reasons": dict(sorted(
            Counter(
                row.get("unsupported_reason", row.get("reason", "unknown"))
                for row in rows if row.get("status") == "unplanned"
            ).items()
        )),
    }

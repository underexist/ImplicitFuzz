"""Explain why a fact-backed gate is not currently renderable."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from implicitfuzz.feedback.control_path import assess_user_control
from implicitfuzz.feedback.capabilities import match_capability
from implicitfuzz.feedback.predicate import resolve_gate_predicate


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _field(row: Any) -> tuple[str | None, int | None]:
    try:
        values = json.loads(row["gated_field_keys_json"] or "[]")
    except (TypeError, json.JSONDecodeError):
        return None, None
    for item in values:
        if isinstance(item, dict) and item.get("key"):
            key = item["key"]
            return key[4:] if key.startswith("sym:") else key, item.get("source_access_fact_id")
    return None, None


def _access_counts(conn: sqlite3.Connection, field: str, source_id: int | None) -> tuple[int, int]:
    if not _has_table(conn, "access_fact"):
        return 0, 0
    rows = conn.execute(
        "SELECT semantic_op FROM access_fact WHERE access_path_symbolic=?", (field,)
    ).fetchall()
    if not rows:
        if source_id is not None:
            rows = conn.execute(
                "SELECT semantic_op FROM access_fact WHERE id=?", (source_id,)
            ).fetchall()
    return len(rows), sum(row[0] == "write" for row in rows)


def _prior_write_count(conn: sqlite3.Connection, field: str, gate_id: int | None) -> int:
    if not _has_table(conn, "gate_prior_write_candidate"):
        return 0
    params: list[Any] = ["sym:" + field]
    query = "SELECT count(*) FROM gate_prior_write_candidate WHERE field_key=?"
    if gate_id is not None:
        query += " AND gate_seed_id=?"
        params.append(gate_id)
    return int(conn.execute(query, tuple(params)).fetchone()[0])


def diagnose_unsupported(conn: sqlite3.Connection, row: Any) -> dict[str, Any]:
    field, source_id = _field(row)
    if field is None:
        return {"reason": "missing_field_identity", "field_ref": None, "capability": None}

    capability = match_capability(field)
    access_count, write_count = _access_counts(conn, field, source_id)
    prior_count = _prior_write_count(conn, field, row["id"])
    base = {
        "field_ref": field,
        "capability": capability["name"] if capability else None,
        "access_facts": access_count,
        "write_facts": write_count,
        "prior_write_candidates": prior_count,
    }
    if access_count == 0:
        return {**base, "reason": "missing_access_evidence"}
    if write_count == 0:
        return {**base, "reason": "missing_write_evidence"}
    if prior_count == 0:
        return {**base, "reason": "missing_prior_write_evidence"}

    predicate = resolve_gate_predicate(conn, row)
    base["predicate"] = predicate
    if predicate["status"] == "pending":
        return {**base, "reason": "predicate_semantics_pending"}
    if predicate["status"] != "resolved" or "field_relation" not in predicate:
        return {**base, "reason": "predicate_ambiguous"}
    if capability is None:
        return {**base, "reason": "unsupported_capability"}
    operator = predicate["field_relation"]["operator"]
    if operator not in capability["relations"]:
        return {**base, "reason": "unsupported_constraint"}
    control_path = assess_user_control(conn, field, row["id"])
    base["control_path"] = control_path
    if control_path["status"] != "strong":
        return {**base, "reason": control_path["reason"]}
    if capability["renderer"] is None:
        return {**base, "reason": "unsupported_renderer"}
    return {**base, "reason": "missing_user_control"}

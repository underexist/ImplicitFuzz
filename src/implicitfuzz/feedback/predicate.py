"""Deterministic recovery of simple LLVM comparison predicates."""

from __future__ import annotations

import re
import sqlite3
from typing import Any


_ICMP_RE = re.compile(
    r"\bicmp\s+(eq|ne|ult|ule|ugt|uge|slt|sle|sgt|sge)\s+"
    r"\S+\s+([^,]+),\s*(.+?)(?:,\s*!dbg|$)"
)
_OPERATORS = {
    "eq": "==",
    "ne": "!=",
    "ult": "<",
    "ule": "<=",
    "ugt": ">",
    "uge": ">=",
    "slt": "<",
    "sle": "<=",
    "sgt": ">",
    "sge": ">=",
}
_INVERSE = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "==": "==", "!=": "!="}
_LITERAL_RE = re.compile(r"[-+]?\d+|0x[0-9a-fA-F]+|null|true|false")


def _is_literal(value: str) -> bool:
    return bool(_LITERAL_RE.fullmatch(value.strip()))


def parse_condition_value(value: str | None) -> dict[str, Any]:
    """Parse an LLVM ``icmp`` condition into a safe scalar relation.

    A relation is considered resolved only when exactly one operand is a
    literal. Two symbolic operands retain the comparison but are not mapped to
    the gated field, because the extractor does not yet provide SSA-to-field
    provenance for both operands.
    """
    match = _ICMP_RE.search(str(value or ""))
    if match is None:
        return {"status": "pending"}
    predicate, lhs, rhs = match.groups()
    lhs, rhs = lhs.strip(), rhs.strip()
    operator = _OPERATORS[predicate]
    result: dict[str, Any] = {
        "status": "resolved" if _is_literal(lhs) ^ _is_literal(rhs) else "ambiguous_operands",
        "operator": operator,
        "lhs": lhs,
        "rhs": rhs,
    }
    if _is_literal(rhs) and not _is_literal(lhs):
        result["field_relation"] = {"operator": operator, "literal": rhs}
    elif _is_literal(lhs) and not _is_literal(rhs):
        result["field_relation"] = {"operator": _INVERSE[operator], "literal": lhs}
    return result


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def resolve_gate_predicate(conn: sqlite3.Connection, row: Any) -> dict[str, Any]:
    """Resolve a gate row from its branch fact, falling back to its summary."""
    if _has_table(conn, "branch_fact"):
        branch_id = row["branch_instruction_id"]
        branch = conn.execute(
            "SELECT condition_value FROM branch_fact WHERE branch_instruction_id=?",
            (branch_id,),
        ).fetchone()
        if branch is not None:
            parsed = parse_condition_value(branch[0])
            if parsed["status"] != "pending":
                parsed["source"] = "branch_fact"
                return parsed
    parsed = parse_condition_value(row["predicate_summary"])
    parsed["source"] = "predicate_summary"
    return parsed


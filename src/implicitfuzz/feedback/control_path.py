"""Conservative user-state control-path checks for fact-backed fields."""

from __future__ import annotations

import sqlite3
from typing import Any


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute("PRAGMA table_info(" + table + ")")}


def assess_user_control(
    conn: sqlite3.Connection, field_ref: str, gate_seed_id: int | None = None
) -> dict[str, Any]:
    """Assess whether a field has an auditable user-controlled write path.

    A direct ``usercopy`` write to the field is strong evidence. A usercopy in
    the same writer function is retained as a weak clue only; it is not enough
    to admit a renderer because the current fact schema does not link that
    usercopy to the specific field.
    """
    if not (_has_table(conn, "access_fact") and _has_table(conn, "gate_prior_write_candidate")):
        return {"status": "missing", "reason": "missing_user_control_path", "evidence": []}
    access_columns = _columns(conn, "access_fact")

    clauses = ["p.field_key = ?"]
    params: list[Any] = ["sym:" + field_ref]
    if gate_seed_id is not None:
        clauses.append("p.gate_seed_id = ?")
        params.append(gate_seed_id)
    prior_rows = conn.execute(
        "SELECT p.write_access_fact_id, p.write_function "
        "FROM gate_prior_write_candidate p WHERE " + " AND ".join(clauses),
        tuple(params),
    ).fetchall()
    strong: list[str] = []
    weak: list[str] = []
    for prior in prior_rows:
        access_kind_column = "access_kind" if "access_kind" in access_columns else "NULL"
        path_column = "access_path_symbolic" if "access_path_symbolic" in access_columns else "NULL"
        source = conn.execute(
            "SELECT semantic_op, " + access_kind_column + ", " + path_column + " "
            "FROM access_fact WHERE id=?",
            (prior[0],),
        ).fetchone()
        if source is None or source[0] != "write":
            continue
        writer = prior[1]
        if source[1] == "usercopy" and source[2] == field_ref:
            strong.append(writer)
            continue
        usercopy = None
        if "function" in access_columns:
            usercopy = conn.execute(
                "SELECT 1 FROM access_fact WHERE function=? AND access_kind=? LIMIT 1",
                (writer, "usercopy"),
            ).fetchone()
        if usercopy is not None:
            weak.append(writer)

    if strong:
        return {
            "status": "strong",
            "reason": "direct_usercopy_write",
            "writer_functions": sorted(set(strong)),
        }
    if weak:
        return {
            "status": "weak",
            "reason": "same_writer_usercopy",
            "writer_functions": sorted(set(weak)),
        }
    return {"status": "missing", "reason": "missing_user_control_path", "evidence": []}

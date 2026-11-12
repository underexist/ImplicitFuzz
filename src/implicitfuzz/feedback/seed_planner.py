"""Fact-backed planning from a judged candidate to a deterministic SeedPlan."""

from __future__ import annotations

import sqlite3
from typing import Any

from implicitfuzz.feedback.action_graph import build_action_graph, target_related_slice
from implicitfuzz.feedback.constraints import ConstraintError, solve_counterfactual
from implicitfuzz.feedback.semantic_signature import make_semantic_signature
from implicitfuzz.feedback.seed_plan import SeedPlan
from implicitfuzz.feedback.template_registry import resolve_template


class SeedPlanError(ValueError):
    """Raised when the evidence cannot justify an executable seed plan."""


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _as_rows(conn: sqlite3.Connection, query: str, params: tuple[Any, ...]):
    old_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(query, params).fetchall()
    finally:
        conn.row_factory = old_factory


def _prior_writes(
    conn: sqlite3.Connection,
    candidate: dict[str, Any],
    field_ref: str,
    preferred_writers: tuple[str, ...] = (),
) -> list[sqlite3.Row]:
    if not _has_table(conn, "gate_prior_write_candidate"):
        return []

    key = candidate.get("field_key") or f"sym:{field_ref}"
    clauses = ["field_key = ?"]
    params: list[Any] = [key]
    if candidate.get("gate_seed_id") is not None:
        clauses.append("gate_seed_id = ?")
        params.append(candidate["gate_seed_id"])
    rows = _as_rows(
        conn,
        "SELECT id, write_access_fact_id, write_function, write_bc_unit, "
        "write_source_location, confidence FROM gate_prior_write_candidate "
        f"WHERE {' AND '.join(clauses)} ORDER BY id",
        tuple(params),
    )
    if not rows:
        return []

    preferred = set(candidate.get("writer_functions") or preferred_writers)
    if preferred:
        rows = [row for row in rows if row["write_function"] in preferred]
        if not rows:
            return []

    # Do not trust only the derived row: re-check its source access fact when
    # the base table is available. This keeps the planner tied to real writes.
    if _has_table(conn, "access_fact"):
        valid: list[sqlite3.Row] = []
        for row in rows:
            source = _as_rows(
                conn,
                "SELECT semantic_op, access_path_symbolic FROM access_fact WHERE id=?",
                (row["write_access_fact_id"],),
            )
            if source and source[0]["semantic_op"] == "write":
                valid.append(row)
        return valid
    return rows


def _register_count(candidate: dict[str, Any]) -> int | None:
    value = candidate.get("register_count")
    if value is None and isinstance(candidate.get("parameter_variant"), dict):
        value = candidate["parameter_variant"].get("register_count")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 16:
        raise SeedPlanError("invalid_register_count")
    return value


def build_seed_plan(conn: sqlite3.Connection, candidate: dict[str, Any]) -> SeedPlan:
    try:
        spec, relation = resolve_template(candidate)
    except ValueError as exc:
        raise SeedPlanError(str(exc)) from exc

    family = spec.family
    field_ref = spec.field_ref
    writes = _prior_writes(conn, candidate, field_ref, spec.writer_functions)
    if not writes:
        raise SeedPlanError("missing_prior_write_evidence")

    register_count = _register_count(candidate)
    try:
        constraint = solve_counterfactual(family, relation, register_count)
    except ConstraintError as exc:
        raise SeedPlanError(str(exc)) from exc
    valid, invalid = dict(constraint.positive), dict(constraint.negative)
    perturbation = {
        "kind": "single_param_boundary" if family == "fixed_file" else "single_state_transition",
        "field": constraint.field,
        "satisfy": next(iter(valid.values())),
        "violate": next(iter(invalid.values())),
        "direction": "forward" if relation == "<" else "reversed",
    }
    parameter_variant = (
        {"register_count": register_count} if register_count is not None else {}
    )
    if parameter_variant:
        perturbation["parameter_variant"] = dict(parameter_variant)
    writer_functions = tuple(dict.fromkeys(row["write_function"] for row in writes))
    source_refs = list(dict.fromkeys(row["write_access_fact_id"] for row in writes))
    evidence_refs = {
        "prior_write": source_refs,
        "writer_functions": list(writer_functions),
        "control_path": [f"{spec.control_source}:{spec.control_token}"],
    }
    try:
        action_graph_obj = build_action_graph(
            family=family,
            prefix=spec.prefix,
            writer_functions=writer_functions,
            target_function=candidate.get("target_function", spec.target_functions[0]),
            control_token=spec.control_token,
            target_field=field_ref,
            evidence_refs=evidence_refs,
        )
        action_graph = target_related_slice(action_graph_obj, "target").to_dict()
    except ValueError as exc:
        raise SeedPlanError(str(exc)) from exc
    semantic_signature = make_semantic_signature({
        "template_family": family,
        "target_field": field_ref,
        "target_function": candidate.get("target_function", spec.target_functions[0]),
        "parameter_variant": parameter_variant,
        "action_graph": action_graph,
        "constraint": constraint.to_dict(),
    })
    plan = SeedPlan(
        seed_id=str(candidate.get("candidate_id", "seed")),
        target_field=field_ref,
        template_family=family,
        relation=relation,
        target_function=candidate.get("target_function", spec.target_functions[0]),
        signal_function=candidate.get("signal_function") or spec.signal_function,
        writer_functions=writer_functions,
        prefix=spec.prefix,
        probe=spec.probe,
        satisfy_values=valid,
        violate_values=invalid,
        object_bindings=spec.object_bindings,
        evidence_refs=evidence_refs,
        perturbation=perturbation,
        parameter_variant=parameter_variant,
        action_graph=action_graph,
        constraint=constraint.to_dict(),
        semantic_signature=semantic_signature,
    )
    return plan

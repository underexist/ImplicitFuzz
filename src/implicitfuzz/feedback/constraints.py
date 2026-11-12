"""Finite, explainable counterfactual constraint solving for seed plans."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


class ConstraintError(ValueError):
    """Raised when a relation cannot be compiled into a v1 counterfactual."""


@dataclass(frozen=True)
class CounterfactualConstraint:
    family: str
    field: str
    relation: str
    positive: dict[str, Any]
    negative: dict[str, Any]
    kind: str
    register_count: int | None = None
    variables: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        result = {
            "family": self.family,
            "field": self.field,
            "relation": self.relation,
            "positive": dict(self.positive),
            "negative": dict(self.negative),
            "kind": self.kind,
            "variables": [dict(variable) for variable in self.variables],
        }
        if self.register_count is not None:
            result["register_count"] = self.register_count
        return result


def _operator(relation: str) -> str:
    match = re.search(r"(>=|<=|==|!=|<|>)", relation or "")
    if not match:
        raise ConstraintError("unsupported_relation")
    operator = match.group(1)
    if operator not in {"<", ">="}:
        raise ConstraintError("unsupported_relation")
    return operator


def _count(register_count: int | None) -> int | None:
    if register_count is None:
        return None
    if isinstance(register_count, bool) or not isinstance(register_count, int):
        raise ConstraintError("invalid_register_count")
    if not 1 <= register_count <= 16:
        raise ConstraintError("invalid_register_count")
    return register_count


def solve_counterfactual(
    family: str, relation: str, register_count: int | None = None
) -> CounterfactualConstraint:
    operator = _operator(relation)
    count = _count(register_count)
    if family == "fixed_file":
        if count is None:
            lower, upper = 1, 5
        else:
            lower, upper = count - 1, count
        if operator == "<":
            positive, negative = lower, upper
        else:
            positive, negative = upper, lower
        return CounterfactualConstraint(
            family,
            "sqe->fd",
            operator,
            {"sqe->fd": positive},
            {"sqe->fd": negative},
            "numeric_boundary",
            count,
            (
                {"name": "N", "type": "count", "domain": [1, 2, 4]},
                {"name": "I", "type": "index", "domain": ["N-1", "N"]},
            ),
        )
    if family == "fixed_buffer":
        registered = {"state": "registered"}
        released = {"state": "registered_then_unregistered"}
        if operator == "<":
            positive, negative = registered, released
        else:
            positive, negative = released, registered
        return CounterfactualConstraint(
            family,
            "io_ring_ctx.nr_user_bufs",
            operator,
            positive,
            negative,
            "state_transition",
            count,
            (
                {"name": "N", "type": "count", "domain": [1, 2, 4]},
                {"name": "state", "type": "lifecycle", "domain": ["registered", "registered_then_unregistered"]},
            ),
        )
    raise ConstraintError("unsupported_template_family")

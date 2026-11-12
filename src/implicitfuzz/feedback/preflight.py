"""Static checks before a SeedPlan is allowed to enter syz-executor."""

from __future__ import annotations

import re
from typing import Any

from implicitfuzz.feedback.seed_plan import SeedPlan


_EXPECTED_FIELDS = {
    "fixed_file": "io_ring_ctx.nr_user_files",
    "fixed_buffer": "io_ring_ctx.nr_user_bufs",
}


def validate_seed_plan(plan: SeedPlan) -> dict[str, Any]:
    checks = [
        "field_identity",
        "prior_write_evidence",
        "user_control_path",
        "counterfactual_values",
    ]
    failed: list[str] = []
    if _EXPECTED_FIELDS.get(plan.template_family) != plan.target_field:
        failed.append("field_identity")
    if not plan.evidence_refs.get("prior_write"):
        failed.append("prior_write_evidence")
    if not plan.evidence_refs.get("control_path"):
        failed.append("user_control_path")
    if plan.satisfy_values == plan.violate_values:
        failed.append("counterfactual_values")
    if plan.action_graph and not plan.action_graph.get("closed"):
        failed.append("action_graph_closure")
    if plan.constraint and plan.constraint.get("positive") == plan.constraint.get("negative"):
        failed.append("constraint_counterfactual")
    return {"passed": not failed, "checks": checks, "failed": failed}


def _fixed_file_value(program: str) -> int | None:
    match = re.search(r"@fd_index=0x([0-9a-fA-F]+)", program)
    return int(match.group(1), 16) if match else None


def validate_assembled_pair(assembled: dict[str, Any]) -> dict[str, Any]:
    family = assembled.get("template_family")
    pos = assembled.get("pos") or ""
    neg = assembled.get("neg") or ""
    if family == "fixed_file":
        pos_value = _fixed_file_value(pos)
        neg_value = _fixed_file_value(neg)
        if pos_value is None or neg_value is None or pos_value == neg_value:
            return {"passed": False, "reason": "missing_single_counterfactual"}
        return {
            "passed": True,
            "difference": {"field": "sqe->fd", "pos": pos_value, "neg": neg_value},
        }
    if family == "fixed_buffer":
        pos_state = "registered_then_unregistered" if "IORING_UNREGISTER_BUFFERS" in pos else "registered"
        neg_state = "registered_then_unregistered" if "IORING_UNREGISTER_BUFFERS" in neg else "registered"
        if pos_state == neg_state:
            return {"passed": False, "reason": "missing_single_counterfactual"}
        return {
            "passed": True,
            "difference": {"field": "io_ring_ctx.nr_user_bufs", "pos": pos_state, "neg": neg_state},
        }
    return {"passed": False, "reason": "unsupported_template_family"}

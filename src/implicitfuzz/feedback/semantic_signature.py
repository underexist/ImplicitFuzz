"""Stable semantic identity for comparing synthesized seeds."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def _graph_identity(graph: dict[str, Any]) -> dict[str, Any]:
    return {
        "nodes": [
            {
                "id": node.get("id"),
                "kind": node.get("kind"),
                "operation": node.get("operation"),
            }
            for node in graph.get("nodes", [])
        ],
        "edges": [
            {
                "source": edge.get("source"),
                "target": edge.get("target"),
                "relation": edge.get("relation"),
                "hardness": edge.get("hardness", "hard"),
            }
            for edge in graph.get("edges", [])
        ],
        "order": graph.get("top_k_orders", [[]])[0]
        if graph.get("top_k_orders")
        else [],
    }


def make_semantic_signature(plan: dict[str, Any]) -> str:
    """Hash semantic structure while deliberately ignoring evidence row IDs."""
    constraint = plan.get("constraint", {})
    payload = {
        "template_version": plan.get("template_version", "1.0"),
        "template_family": plan.get("template_family"),
        "target_field": plan.get("target_field"),
        "target_function": plan.get("target_function"),
        "constraint": {
            "kind": constraint.get("kind"),
            "field": constraint.get("field"),
            "relation": constraint.get("relation"),
            "positive": constraint.get("positive"),
            "negative": constraint.get("negative"),
            "variables": constraint.get("variables", []),
        },
        "parameter_variant": plan.get("parameter_variant", {}),
        "action_graph": _graph_identity(plan.get("action_graph", {})),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]

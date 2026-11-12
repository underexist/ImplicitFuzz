"""Intermediate representation for fact-backed executable seed plans."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class SeedPlan:
    """A deterministic plan for rendering a positive/negative syz pair."""

    seed_id: str
    target_field: str
    template_family: str
    relation: str
    target_function: str
    signal_function: str | None
    writer_functions: tuple[str, ...]
    prefix: tuple[str, ...]
    probe: str
    satisfy_values: dict[str, Any]
    violate_values: dict[str, Any]
    object_bindings: tuple[dict[str, str], ...]
    evidence_refs: dict[str, list[Any]]
    perturbation: dict[str, Any]
    status: str = "renderable"
    parameter_variant: dict[str, Any] = field(default_factory=dict)
    action_graph: dict[str, Any] = field(default_factory=dict)
    constraint: dict[str, Any] = field(default_factory=dict)
    semantic_signature: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return JSON-compatible data with stable list representations."""
        return {
            "seed_id": self.seed_id,
            "target_field": self.target_field,
            "template_family": self.template_family,
            "relation": self.relation,
            "target_function": self.target_function,
            "signal_function": self.signal_function,
            "writer_functions": list(self.writer_functions),
            "prefix": list(self.prefix),
            "probe": self.probe,
            "satisfy_values": dict(self.satisfy_values),
            "violate_values": dict(self.violate_values),
            "object_bindings": [dict(item) for item in self.object_bindings],
            "evidence_refs": {
                key: list(value) for key, value in self.evidence_refs.items()
            },
            "perturbation": dict(self.perturbation),
            "status": self.status,
            "parameter_variant": dict(self.parameter_variant),
            "action_graph": {
                key: list(value) if isinstance(value, tuple) else value
                for key, value in self.action_graph.items()
            },
            "constraint": dict(self.constraint),
            "semantic_signature": self.semantic_signature,
        }

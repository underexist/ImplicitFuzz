"""Small serializable action graphs used by fact-backed seed synthesis."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


_RELATIONS = {
    "produces",
    "consumes",
    "writes",
    "reads",
    "controls",
    "invalidates",
    "precedes",
}
_HARDNESS = {"hard", "soft", "unknown"}


@dataclass(frozen=True)
class ActionNode:
    id: str
    kind: str
    operation: str
    evidence_refs: tuple[Any, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "operation": self.operation,
            "evidence_refs": list(self.evidence_refs),
        }


@dataclass(frozen=True)
class ActionEdge:
    source: str
    target: str
    relation: str
    hardness: str = "hard"
    confidence: float = 1.0
    reason: str = "template_dependency"
    evidence_refs: tuple[Any, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "relation": self.relation,
            "hardness": self.hardness,
            "confidence": self.confidence,
            "reason": self.reason,
            "evidence_refs": list(self.evidence_refs),
        }


@dataclass(frozen=True)
class ActionGraph:
    nodes: tuple[ActionNode, ...]
    edges: tuple[ActionEdge, ...]
    evidence_refs: dict[str, list[Any]]

    def closed(self) -> bool:
        node_ids = [node.id for node in self.nodes]
        if len(node_ids) != len(set(node_ids)):
            return False
        known = set(node_ids)
        return all(
            edge.source in known
            and edge.target in known
            and edge.relation in _RELATIONS
            and edge.hardness in _HARDNESS
            and 0.0 <= edge.confidence <= 1.0
            for edge in self.edges
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "nodes": [node.to_dict() for node in self.nodes],
            "edges": [edge.to_dict() for edge in self.edges],
            "evidence_refs": {
                key: list(value) for key, value in self.evidence_refs.items()
            },
            "closed": self.closed(),
            "top_k_orders": [list(order) for order in top_k_orders(self, 4)]
            if self.closed()
            else [],
        }


class ActionGraphError(ValueError):
    """Raised when a dependency graph cannot be sliced or ordered."""


def target_related_slice(graph: ActionGraph, target_id: str) -> ActionGraph:
    """Keep the target and the transitive prerequisites that can reach it."""
    if target_id not in {node.id for node in graph.nodes}:
        raise ActionGraphError("missing_target_node")
    incoming: dict[str, set[str]] = {node.id: set() for node in graph.nodes}
    for edge in graph.edges:
        incoming[edge.target].add(edge.source)
    keep = {target_id}
    frontier = [target_id]
    while frontier:
        current = frontier.pop()
        for predecessor in incoming[current]:
            if predecessor not in keep:
                keep.add(predecessor)
                frontier.append(predecessor)
    nodes = tuple(node for node in graph.nodes if node.id in keep)
    edges = tuple(
        edge for edge in graph.edges if edge.source in keep and edge.target in keep
    )
    return ActionGraph(nodes, edges, graph.evidence_refs)


def top_k_orders(graph: ActionGraph, k: int = 4) -> list[tuple[str, ...]]:
    """Enumerate at most ``k`` deterministic topological orders."""
    if k <= 0:
        raise ActionGraphError("invalid_search_k")
    if not graph.closed():
        raise ActionGraphError("non_closed_action_graph")
    node_ids = tuple(node.id for node in graph.nodes)
    predecessors: dict[str, set[str]] = {node_id: set() for node_id in node_ids}
    for edge in graph.edges:
        predecessors[edge.target].add(edge.source)
    results: list[tuple[str, ...]] = []

    def visit(done: set[str], order: list[str]) -> None:
        if len(results) >= k:
            return
        if len(done) == len(node_ids):
            results.append(tuple(order))
            return
        available = [
            node_id for node_id in node_ids
            if node_id not in done and predecessors[node_id] <= done
        ]
        if not available:
            raise ActionGraphError("dependency_cycle")
        for node_id in available:
            visit(done | {node_id}, order + [node_id])
            if len(results) >= k:
                return

    visit(set(), [])
    return results


def build_action_graph(
    family: str,
    prefix: tuple[str, ...],
    writer_functions: tuple[str, ...],
    target_function: str,
    control_token: str,
    target_field: str,
    evidence_refs: dict[str, list[Any]],
) -> ActionGraph:
    """Build the deterministic closed graph for a resolved template family."""
    if family == "fixed_file":
        nodes = (
            ActionNode("file", "produce", prefix[0]),
            ActionNode("fd", "resource", "file-descriptor"),
            ActionNode("ring", "produce", prefix[1]),
            ActionNode("ring_handle", "resource", "io-uring-ring"),
            ActionNode("register", "write", prefix[2], tuple(evidence_refs.get("prior_write", []))),
            ActionNode("field", "state", target_field),
            ActionNode("probe", "control", prefix[3]),
            ActionNode("target", "read", target_function),
        )
        edges = (
            ActionEdge("file", "fd", "produces"),
            ActionEdge("fd", "register", "consumes"),
            ActionEdge("ring", "ring_handle", "produces"),
            ActionEdge("ring_handle", "register", "consumes"),
            ActionEdge("ring_handle", "probe", "consumes"),
            ActionEdge("register", "probe", "precedes"),
            ActionEdge("register", "field", "writes"),
            ActionEdge("field", "target", "reads"),
            ActionEdge("probe", "target", "controls", "soft", 0.8, "control_path_template"),
        )
    elif family == "fixed_buffer":
        nodes = (
            ActionNode("ring", "produce", prefix[1]),
            ActionNode("ring_handle", "resource", "io-uring-ring"),
            ActionNode("register", "write", prefix[2], tuple(evidence_refs.get("prior_write", []))),
            ActionNode("field", "state", target_field),
            ActionNode("probe", "control", prefix[3]),
            ActionNode("target", "read", target_function),
            ActionNode("unregister", "invalidate", "io_uring_register$IORING_REGISTER_UNREGISTER_BUFFERS"),
        )
        edges = (
            ActionEdge("ring", "ring_handle", "produces"),
            ActionEdge("ring_handle", "register", "consumes"),
            ActionEdge("register", "probe", "precedes"),
            ActionEdge("register", "field", "writes"),
            ActionEdge("field", "target", "reads"),
            ActionEdge("probe", "target", "controls", "soft", 0.8, "control_path_template"),
            ActionEdge("unregister", "probe", "precedes"),
            ActionEdge("unregister", "field", "invalidates"),
        )
    else:
        raise ValueError("unsupported_template_family")
    graph = ActionGraph(nodes, edges, {
        "prior_write": list(evidence_refs.get("prior_write", [])),
        "control_path": [f"{prefix[-1]}:{control_token}"],
        "writer_functions": list(writer_functions),
    })
    if not graph.closed():
        raise ValueError("non_closed_action_graph")
    return graph

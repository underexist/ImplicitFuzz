import pytest

from implicitfuzz.feedback.action_graph import (
    ActionEdge,
    ActionGraph,
    ActionNode,
    target_related_slice,
    top_k_orders,
)
from implicitfuzz.feedback.constraints import ConstraintError, solve_counterfactual
from implicitfuzz.feedback.semantic_signature import make_semantic_signature
from implicitfuzz.feedback.seed_planner import build_seed_plan

from tests.test_seed_planner import _candidate, _db


def test_numeric_boundary_solver_derives_parameterized_counterfactual():
    constraint = solve_counterfactual("fixed_file", "fd < nr_user_files", 4)

    assert constraint.field == "sqe->fd"
    assert constraint.relation == "<"
    assert constraint.positive == {"sqe->fd": 3}
    assert constraint.negative == {"sqe->fd": 4}
    assert constraint.kind == "numeric_boundary"
    assert constraint.variables[0]["name"] == "N"


def test_numeric_boundary_solver_rejects_unsupported_relation():
    with pytest.raises(ConstraintError, match="unsupported_relation"):
        solve_counterfactual("fixed_file", "fd == nr_user_files", 2)


def test_fixed_file_plan_contains_closed_action_graph_and_constraint():
    plan = build_seed_plan(_db(), _candidate())

    graph = plan.action_graph
    node_ids = {node["id"] for node in graph["nodes"]}
    relations = {edge["relation"] for edge in graph["edges"]}
    assert {"file", "ring", "register", "probe", "target"} <= node_ids
    assert {"produces", "writes", "controls", "reads"} <= relations
    assert graph["closed"] is True
    assert graph["evidence_refs"]["prior_write"] == [91]
    assert all(edge.get("hardness") in {"hard", "soft", "unknown"} for edge in graph["edges"])
    assert graph["top_k_orders"]
    assert graph["top_k_orders"][0][-1] == "target"
    assert plan.constraint["kind"] == "numeric_boundary"
    assert plan.constraint["positive"] == {"sqe->fd": 1}
    assert plan.constraint["negative"] == {"sqe->fd": 5}


def test_fixed_buffer_plan_records_unregister_invalidation():
    candidate = _candidate("fixed_buffer")
    candidate.update(
        target_function="io_prep_rw",
        signal_function="io_prep_rw",
        field_ref="io_ring_ctx.nr_user_bufs",
        param_align={
            "relation": "buf_index < nr_user_bufs",
            "field": "sqe->buf_index",
            "bound": "ctx->nr_user_bufs",
        },
    )
    conn = _db()
    conn.execute(
        "UPDATE gate_prior_write_candidate SET field_key='sym:io_ring_ctx.nr_user_bufs', "
        "write_access_fact_id=92, write_function='io_sqe_buffers_register'"
    )
    conn.execute(
        "UPDATE access_fact SET id=92, function='io_sqe_buffers_register', "
        "access_path_symbolic='io_ring_ctx.nr_user_bufs'"
    )

    plan = build_seed_plan(conn, candidate)
    node_ids = {node["id"] for node in plan.action_graph["nodes"]}
    invalidations = {
        edge["relation"] for edge in plan.action_graph["edges"]
        if edge["source"] == "unregister"
    }
    assert "unregister" in node_ids
    assert "invalidates" in invalidations
    assert plan.constraint["kind"] == "state_transition"
    assert plan.to_dict()["action_graph"]["closed"] is True


def test_constraint_is_deterministically_serializable():
    constraint = solve_counterfactual("fixed_buffer", "buf_index < nr_user_bufs", 2)
    assert constraint.to_dict() == constraint.to_dict()


def test_target_slice_removes_unrelated_actions_and_top_k_is_bounded():
    graph = ActionGraph(
        nodes=(
            ActionNode("setup", "produce", "setup"),
            ActionNode("target", "read", "target"),
            ActionNode("noise", "produce", "noise"),
        ),
        edges=(ActionEdge("setup", "target", "precedes"),),
        evidence_refs={},
    )
    sliced = target_related_slice(graph, "target")
    assert {node.id for node in sliced.nodes} == {"setup", "target"}
    assert len(top_k_orders(sliced, 4)) == 1


def test_semantic_signature_ignores_evidence_but_changes_constraint():
    plan = build_seed_plan(_db(), _candidate())
    first = make_semantic_signature(plan.to_dict())
    changed = dict(plan.to_dict())
    changed["evidence_refs"] = {"prior_write": [999], "writer_functions": ["other"]}
    assert make_semantic_signature(changed) == first
    changed["constraint"] = dict(changed["constraint"])
    changed["constraint"]["positive"] = {"sqe->fd": 0}
    assert make_semantic_signature(changed) != first

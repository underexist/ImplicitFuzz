import json
import sqlite3

import pytest

from implicitfuzz.feedback.seed_planner import SeedPlanError, build_seed_plan


def _db(*, writer=True):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE gate_prior_write_candidate (
          id INTEGER PRIMARY KEY,
          gate_seed_id INTEGER,
          field_key TEXT,
          field_key_kind TEXT,
          write_access_fact_id INTEGER,
          write_function TEXT,
          write_bc_unit TEXT,
          write_source_location TEXT,
          basis TEXT,
          confidence TEXT,
          status TEXT
        );
        CREATE TABLE access_fact (
          id INTEGER PRIMARY KEY,
          function TEXT,
          bc_unit TEXT,
          semantic_op TEXT,
          access_path_symbolic TEXT,
          field_type TEXT,
          access_path_numeric TEXT,
          confidence TEXT
        );
        """
    )
    if writer:
        conn.execute(
            "INSERT INTO gate_prior_write_candidate VALUES "
            "(7, 11, 'sym:io_ring_ctx.nr_user_files', 'symbolic', 91, "
            "'io_sqe_files_register', 'rsrc.bc', 'rsrc.c:967', "
            "'symbolic_field_key', 'medium', 'awaiting_execution')"
        )
        conn.execute(
            "INSERT INTO access_fact VALUES "
            "(91, 'io_sqe_files_register', 'rsrc.bc', 'write', "
            "'io_ring_ctx.nr_user_files', 'unsigned int', '[160]', 'high')"
        )
    return conn


def _candidate(family="fixed_file"):
    return {
        "candidate_id": "read_fixed_file",
        "gate_family": family,
        "target_function": "io_file_get_fixed",
        "signal_function": "io_read",
        "field_ref": "io_ring_ctx.nr_user_files",
        "param_align": {
            "relation": "<",
            "field": "sqe->fd",
            "bound": "ctx->nr_user_files",
        },
        "gate_seed_id": 11,
        "control_path": [
            {"kind": "syscall_arg", "token": "sqe->fd", "source": "io_uring_enter"}
        ],
    }


def test_build_seed_plan_uses_prior_write_and_control_path_facts():
    plan = build_seed_plan(_db(), _candidate())
    assert plan.status == "renderable"
    assert plan.target_field == "io_ring_ctx.nr_user_files"
    assert plan.writer_functions == ("io_sqe_files_register",)
    assert plan.prefix == (
        "openat",
        "io_uring_setup",
        "io_uring_register$IORING_REGISTER_FILES",
        "syz_io_uring_submit",
        "io_uring_enter",
    )
    assert plan.satisfy_values == {"sqe->fd": 1}
    assert plan.violate_values == {"sqe->fd": 5}
    assert plan.evidence_refs["prior_write"] == [91]
    assert plan.evidence_refs["control_path"] == ["io_uring_enter:sqe->fd"]


def test_build_seed_plan_rejects_missing_writer_evidence():
    with pytest.raises(SeedPlanError, match="missing_prior_write_evidence"):
        build_seed_plan(_db(writer=False), _candidate())


def test_build_seed_plan_derives_control_path_from_template():
    candidate = {
        "candidate_id": "read_fixed_file_auto",
        "field_ref": "io_ring_ctx.nr_user_files",
        "relation": "fd < nr_user_files",
        "operation": "READ",
        "target_function": "io_file_get_fixed",
        "signal_function": "io_read",
        "gate_seed_id": 11,
    }
    plan = build_seed_plan(_db(), candidate)
    assert plan.template_family == "fixed_file"
    assert plan.evidence_refs["control_path"] == ["io_uring_enter:sqe->fd"]
    assert plan.evidence_refs["writer_functions"] == ["io_sqe_files_register"]


def test_auto_template_ignores_manual_control_path_and_derives_fixed_buffer():
    candidate = {
        "candidate_id": "fixed_buffer_auto",
        "field_ref": "io_ring_ctx.nr_user_bufs",
        "relation": "buf_index < nr_user_bufs",
        "operation": "READ_FIXED",
        "target_function": "io_prep_rw",
        "signal_function": "io_prep_rw",
        "gate_seed_id": 11,
        "control_path": [{"token": "wrong_token", "source": "manual"}],
    }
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
    assert plan.template_family == "fixed_buffer"
    assert plan.evidence_refs["control_path"] == ["io_uring_enter:sqe->buf_index"]
    assert plan.writer_functions == ("io_sqe_buffers_register",)


def test_fixed_buffer_plan_has_state_counterfactual():
    candidate = _candidate("fixed_buffer")
    candidate.update(
        target_function="io_prep_rw",
        signal_function="io_prep_rw",
        field_ref="io_ring_ctx.nr_user_bufs",
        param_align={
            "relation": "<",
            "field": "sqe->buf_index",
            "bound": "ctx->nr_user_bufs",
        },
        control_path=[
            {"kind": "syscall_arg", "token": "sqe->buf_index", "source": "io_uring_enter"}
        ],
    )
    conn = _db()
    conn.execute(
        "UPDATE gate_prior_write_candidate SET field_key='sym:io_ring_ctx.nr_user_bufs', "
        "write_access_fact_id=92, write_function='io_register_buffers'"
    )
    conn.execute(
        "UPDATE access_fact SET id=92, function='io_register_buffers', "
        "access_path_symbolic='io_ring_ctx.nr_user_bufs'"
    )
    plan = build_seed_plan(conn, candidate)
    assert plan.template_family == "fixed_buffer"
    assert plan.satisfy_values == {"state": "registered"}
    assert plan.violate_values == {"state": "registered_then_unregistered"}


def test_seed_plan_is_deterministically_serializable():
    plan = build_seed_plan(_db(), _candidate())
    encoded = plan.to_dict()
    assert json.dumps(encoded, sort_keys=True) == json.dumps(plan.to_dict(), sort_keys=True)
    assert encoded["perturbation"]["kind"] == "single_param_boundary"


def test_seed_plan_parameter_variant_uses_requested_registration_count():
    candidate = _candidate()
    candidate["register_count"] = 4
    plan = build_seed_plan(_db(), candidate)
    assert plan.parameter_variant == {"register_count": 4}
    assert plan.satisfy_values == {"sqe->fd": 3}
    assert plan.violate_values == {"sqe->fd": 4}

import json
import sqlite3

from implicitfuzz.feedback.batch_eval import build_batch_candidates
from execverify.run_batch_feedback import run_batch_feedback


def _db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE gate_seed_candidate (
          id INTEGER, function TEXT, bc_unit TEXT,
          branch_instruction_id TEXT, gated_field_keys_json TEXT
        );
        CREATE TABLE gate_prior_write_candidate (
          id INTEGER, gate_seed_id INTEGER, field_key TEXT,
          write_access_fact_id INTEGER, write_function TEXT,
          write_bc_unit TEXT, write_source_location TEXT, confidence TEXT
        );
        CREATE TABLE access_fact (
          id INTEGER, semantic_op TEXT, access_path_symbolic TEXT
        );
        INSERT INTO gate_seed_candidate VALUES
          (1, 'gate_a', 'rsrc.bc', 'b1', '[{"key":"sym:io_ring_ctx.nr_user_files"}]'),
          (2, 'gate_b', 'rsrc.bc', 'b2', '[{"key":"sym:io_ring_ctx.nr_user_files"}]');
        INSERT INTO gate_prior_write_candidate VALUES
          (11, 1, 'sym:io_ring_ctx.nr_user_files', 101, 'io_sqe_files_register', 'rsrc.bc', 'rsrc.c:1', 'high'),
          (12, 2, 'sym:io_ring_ctx.nr_user_files', 101, 'io_sqe_files_register', 'rsrc.bc', 'rsrc.c:1', 'high');
        INSERT INTO access_fact VALUES
          (101, 'write', 'io_ring_ctx.nr_user_files');
        """
    )
    return conn


def test_batch_feedback_records_each_gate_and_repeats():
    rows = build_batch_candidates(_db())
    calls = []

    def executor(pos, neg, signal):
        calls.append((pos, neg, signal))
        return 19, 0

    view = run_batch_feedback(rows, executor, "bzImage@test", repeats=2)
    assert len(view) == 4
    assert len(calls) == 4
    assert all(row["execution_status"] == "verified" for row in view)
    assert all(row["repeat_index"] in (1, 2) for row in view)
    assert all(row["program_reuse_key"] for row in view)

import json
import sqlite3

from implicitfuzz.feedback.batch_eval import (
    build_batch_candidates,
    summarize_batch,
)


def _db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE gate_seed_candidate (
          id INTEGER PRIMARY KEY,
          function TEXT,
          bc_unit TEXT,
          branch_instruction_id TEXT,
          gated_field_keys_json TEXT
        );
        CREATE TABLE gate_prior_write_candidate (
          id INTEGER PRIMARY KEY,
          gate_seed_id INTEGER,
          field_key TEXT,
          write_access_fact_id INTEGER,
          write_function TEXT,
          write_bc_unit TEXT,
          write_source_location TEXT,
          confidence TEXT
        );
        CREATE TABLE access_fact (
          id INTEGER PRIMARY KEY,
          semantic_op TEXT,
          access_path_symbolic TEXT
        );
        """
    )
    keys = lambda field: json.dumps([{"key": "sym:" + field}])
    conn.executemany(
        "INSERT INTO gate_seed_candidate VALUES (?, ?, ?, ?, ?)",
        [(1, "gate_a", "rsrc.bc", "b1", keys("io_ring_ctx.nr_user_files")),
         (2, "gate_b", "rsrc.bc", "b2", keys("io_ring_ctx.nr_user_bufs")),
         (3, "gate_c", "rw.bc", "b3", keys("io_kiocb.flags"))],
    )
    conn.executemany(
        "INSERT INTO gate_prior_write_candidate VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [(11, 1, "sym:io_ring_ctx.nr_user_files", 101, "io_sqe_files_register", "rsrc.bc", "rsrc.c:1", "high"),
         (12, 2, "sym:io_ring_ctx.nr_user_bufs", 102, "io_sqe_buffers_register", "rsrc.bc", "rsrc.c:2", "high"),
         (13, 3, "sym:io_kiocb.flags", 103, "io_read", "rw.bc", "rw.c:3", "high")],
    )
    conn.executemany(
        "INSERT INTO access_fact VALUES (?, ?, ?)",
        [(101, "write", "io_ring_ctx.nr_user_files"),
         (102, "write", "io_ring_ctx.nr_user_bufs"),
         (103, "write", "io_kiocb.flags")],
    )
    return conn


def test_batch_candidates_cover_supported_gate_sites_and_reject_unsupported():
    rows = build_batch_candidates(_db())
    by_id = {row["gate_seed_id"]: row for row in rows}
    assert by_id[1]["status"] == "renderable"
    assert by_id[2]["status"] == "renderable"
    assert by_id[3]["status"] == "unplanned"
    assert by_id[3]["reason"] == "unsupported_template_candidate"


def test_batch_summary_separates_coverage_and_rejections():
    summary = summarize_batch([
        {"status": "renderable", "template_family": "fixed_file", "assembly_preflight": True},
        {"status": "renderable", "template_family": "fixed_buffer", "assembly_preflight": True},
        {"status": "unplanned", "reason": "missing_prior_write_evidence"},
    ])
    assert summary["total"] == 3
    assert summary["renderable"] == 2
    assert summary["assembly_preflight_pass"] == 2
    assert summary["by_family"] == {"fixed_buffer": 1, "fixed_file": 1}
    assert summary["reasons"] == {"missing_prior_write_evidence": 1}

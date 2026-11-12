import json
import sqlite3

from implicitfuzz.feedback.capabilities import match_capability
from implicitfuzz.feedback.unsupported import diagnose_unsupported


def _db(predicate="branch gated on io_kiocb.flags (static skeleton; predicate semantics pending)"):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE gate_seed_candidate (
          id INTEGER PRIMARY KEY,
          function TEXT,
          predicate_summary TEXT,
          branch_instruction_id TEXT,
          gated_field_keys_json TEXT
        );
        CREATE TABLE access_fact (
          id INTEGER PRIMARY KEY,
          semantic_op TEXT,
          access_path_symbolic TEXT
        );
        CREATE TABLE gate_prior_write_candidate (
          id INTEGER PRIMARY KEY,
          gate_seed_id INTEGER,
          field_key TEXT,
          write_access_fact_id INTEGER,
          write_function TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO gate_seed_candidate VALUES (1, 'io_read', ?, 'b1', ?)",
        (predicate, json.dumps([{"key": "sym:io_kiocb.flags", "source_access_fact_id": 7}]))
    )
    conn.execute(
        "INSERT INTO access_fact VALUES (7, 'write', 'io_kiocb.flags')"
    )
    conn.execute(
        "INSERT INTO gate_prior_write_candidate VALUES "
        "(1, 1, 'sym:io_kiocb.flags', 7, 'io_read')"
    )
    return conn


def test_capability_registry_matches_flags_without_claiming_renderer():
    capability = match_capability("io_kiocb.flags")
    assert capability["name"] == "scalar_flags"
    assert capability["renderer"] is None
    assert "<" in capability["relations"]


def test_diagnosis_keeps_pending_predicate_separate_from_renderer_gap():
    row = _db().execute("SELECT * FROM gate_seed_candidate WHERE id=1").fetchone()
    result = diagnose_unsupported(_db(), row)
    assert result["reason"] == "predicate_semantics_pending"
    assert result["capability"] == "scalar_flags"


def test_diagnosis_reports_missing_write_evidence():
    conn = _db()
    conn.execute("DELETE FROM access_fact")
    conn.execute(
        "INSERT INTO access_fact VALUES (8, 'read', 'io_kiocb.flags')"
    )
    row = conn.execute("SELECT * FROM gate_seed_candidate WHERE id=1").fetchone()
    result = diagnose_unsupported(conn, row)
    assert result["reason"] == "missing_write_evidence"


def test_diagnosis_uses_field_wide_access_facts_when_source_fact_is_a_read():
    conn = _db()
    conn.execute("UPDATE access_fact SET semantic_op='read' WHERE id=7")
    conn.execute(
        "INSERT INTO access_fact VALUES (8, 'write', 'io_kiocb.flags')"
    )
    row = conn.execute("SELECT * FROM gate_seed_candidate WHERE id=1").fetchone()
    result = diagnose_unsupported(conn, row)
    assert result["reason"] == "predicate_semantics_pending"
    assert result["access_facts"] == 2
    assert result["write_facts"] == 1


def test_diagnosis_reports_no_field_identity():
    conn = _db()
    conn.execute("UPDATE gate_seed_candidate SET gated_field_keys_json='[]' WHERE id=1")
    row = conn.execute("SELECT * FROM gate_seed_candidate WHERE id=1").fetchone()
    result = diagnose_unsupported(conn, row)
    assert result["reason"] == "missing_field_identity"


def test_diagnosis_uses_resolved_branch_predicate_before_control_path_gate():
    conn = _db()
    conn.execute(
        "CREATE TABLE branch_fact (branch_instruction_id TEXT, condition_value TEXT)"
    )
    conn.execute("INSERT INTO branch_fact VALUES ('b1', '%4 = icmp eq i32 %3, 0')")
    row = conn.execute("SELECT * FROM gate_seed_candidate WHERE id=1").fetchone()
    result = diagnose_unsupported(conn, row)
    assert result["predicate"]["status"] == "resolved"
    assert result["predicate"]["field_relation"] == {"operator": "==", "literal": "0"}
    assert result["reason"] == "missing_user_control_path"
    assert result["control_path"]["status"] == "missing"

import json
import sqlite3

from implicitfuzz.feedback.control_path import assess_user_control


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE access_fact (
          id INTEGER PRIMARY KEY,
          function TEXT,
          semantic_op TEXT,
          access_kind TEXT,
          access_path_symbolic TEXT,
          base_object_json TEXT
        );
        CREATE TABLE gate_prior_write_candidate (
          gate_seed_id INTEGER,
          field_key TEXT,
          write_access_fact_id INTEGER,
          write_function TEXT
        );
        """
    )
    return conn


def test_direct_usercopy_write_is_strong_control_evidence():
    conn = _db()
    conn.execute(
        "INSERT INTO access_fact VALUES (1, 'io_prep_rw', 'write', 'usercopy', 'io_rw.flags', ?)",
        (json.dumps({"object_scope": "formal_param", "value": "io_prep_rw:0"}),),
    )
    conn.execute(
        "INSERT INTO gate_prior_write_candidate VALUES (7, 'sym:io_rw.flags', 1, 'io_prep_rw')"
    )
    result = assess_user_control(conn, "io_rw.flags", 7)
    assert result["status"] == "strong"
    assert result["reason"] == "direct_usercopy_write"


def test_same_writer_usercopy_is_reported_as_weak_not_admitted():
    conn = _db()
    conn.executemany(
        "INSERT INTO access_fact VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, "io_prep_rw", "write", "direct_store", "io_rw.flags", "{}"),
            (2, "io_prep_rw", "read", "usercopy", None, "{}"),
        ],
    )
    conn.execute(
        "INSERT INTO gate_prior_write_candidate VALUES (7, 'sym:io_rw.flags', 1, 'io_prep_rw')"
    )
    result = assess_user_control(conn, "io_rw.flags", 7)
    assert result["status"] == "weak"
    assert result["reason"] == "same_writer_usercopy"


def test_missing_usercopy_path_is_not_admitted():
    conn = _db()
    conn.execute(
        "INSERT INTO access_fact VALUES (1, 'io_rsrc_data_alloc', 'write', 'direct_store', 'io_rsrc_data.nr', '{}')"
    )
    conn.execute(
        "INSERT INTO gate_prior_write_candidate VALUES (7, 'sym:io_rsrc_data.nr', 1, 'io_rsrc_data_alloc')"
    )
    result = assess_user_control(conn, "io_rsrc_data.nr", 7)
    assert result["status"] == "missing"
    assert result["reason"] == "missing_user_control_path"

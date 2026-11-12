import json
import sqlite3

from implicitfuzz.feedback.predicate import parse_condition_value, resolve_gate_predicate


def test_parse_llvm_icmp_with_constant_into_field_relation():
    result = parse_condition_value("  %4 = icmp ult i32 %3, 8, !dbg !1")
    assert result == {
        "status": "resolved",
        "operator": "<",
        "lhs": "%3",
        "rhs": "8",
        "field_relation": {"operator": "<", "literal": "8"},
    }


def test_parse_llvm_icmp_inverts_relation_when_constant_is_left_operand():
    result = parse_condition_value("%7 = icmp ugt i32 0, %6")
    assert result["status"] == "resolved"
    assert result["field_relation"] == {"operator": "<", "literal": "0"}


def test_parse_llvm_icmp_keeps_two_variable_comparison_ambiguous():
    result = parse_condition_value("%7 = icmp ugt i32 %6, %5")
    assert result["status"] == "ambiguous_operands"
    assert result["operator"] == ">"


def test_resolve_gate_predicate_reads_branch_fact_by_instruction_id():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE branch_fact (
          branch_instruction_id TEXT,
          condition_value TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO branch_fact VALUES (?, ?)",
        ("b1", "%4 = icmp eq i32 %3, 0"),
    )
    row = {"branch_instruction_id": "b1", "predicate_summary": "pending"}
    result = resolve_gate_predicate(conn, row)
    assert result["status"] == "resolved"
    assert result["field_relation"] == {"operator": "==", "literal": "0"}


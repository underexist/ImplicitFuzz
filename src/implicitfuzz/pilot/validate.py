"""Deterministic validation gates for cold-judge predicates.

The legacy validators remain available for old audit records; bundle-aware
callers use slice support and conservative synthesis checks as additional
guards.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import jsonschema

from implicitfuzz.reconcile.layout import LayoutIndex
from implicitfuzz.reconcile.field_existence import reconcile_field

PREDICATE_SCHEMA_PATH = Path(__file__).parent / "predicate_schema.json"

_SETTABLE_PARAMS = (
    "sqe->fd", "sqe->buf_index", "sqe->addr", "sqe->addr2",
    "sqe->len", "sqe->off", "sqe->rw_flags", "sqe->flags",
    "sqe->opcode", "sqe->splice_fd_in", "buf_index", "file_index",
    "nr_args", "fd", "addr", "len", "off", "opcode", "bgid",
)


def validate_schema(predicate: dict) -> bool:
    schema = json.loads(PREDICATE_SCHEMA_PATH.read_text())
    try:
        jsonschema.validate(predicate, schema)
        return True
    except jsonschema.ValidationError:
        return False


def _split_field_ref(field_ref: str):
    if "." not in field_ref:
        return None
    struct, member = field_ref.rsplit(".", 1)
    if not struct or not member:
        return None
    return struct, member


def validate_field_existence(conn: sqlite3.Connection, predicate: dict) -> dict:
    layout = LayoutIndex(conn)
    per_term = []
    for t in predicate.get("terms", []):
        parts = _split_field_ref(t.get("field_ref", ""))
        if parts is None:
            per_term.append({"field_ref": t.get("field_ref"), "status": "unconfirmed",
                             "access_fact_id": None})
            continue
        m = reconcile_field(conn, layout, parts[0], parts[1])
        per_term.append({"field_ref": t["field_ref"], "status": m.status,
                         "access_fact_id": m.access_fact_id})
    if per_term:
        passed = all(r["status"] != "unconfirmed" for r in per_term)
    else:
        passed = bool(predicate.get("abstain", False))
    return {"passed": passed, "per_term": per_term}


def _field_parts(field_ref: str):
    if not isinstance(field_ref, str) or "." not in field_ref:
        return None, None
    struct, member = field_ref.rsplit(".", 1)
    return (struct, member) if struct and member else (None, None)


def _bundle_text(bundle: dict) -> str:
    slices = bundle.get("code_slices", [])
    text = "\n".join(
        str(s.get("label", "")) + "\n" + str(s.get("text", ""))
        for s in slices
    )
    return text.lower()


def _member_in_text(member: str, text: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9_]){re.escape(member.lower())}(?![a-z0-9_])", text))


def _ledger_has_field(bundle: dict, field_ref: str, *, writes_only: bool = False) -> bool:
    for row in bundle.get("ledger", []):
        if writes_only and row.get("semantic_op") != "write":
            continue
        if row.get("access_path_symbolic") == field_ref:
            return True
    return False


def validate_slice_support(bundle: dict, predicate: dict) -> dict:
    """Check that each predicted field is grounded in the supplied bundle.

    This is intentionally independent from the SQLite field-existence check:
    the latter asks whether a field exists in the corpus, while this check asks
    whether the judge was allowed to infer it from this frozen slice/ledger.
    """
    per_term = []
    source_text = _bundle_text(bundle)
    clues_text = "\n".join(str(v).lower() for v in bundle.get("field_clues", []))
    for term in predicate.get("terms", []):
        field_ref = term.get("field_ref", "")
        _, member = _field_parts(field_ref)
        evidence = []
        if member and _member_in_text(member, clues_text):
            evidence.append("field_clue")
        if _ledger_has_field(bundle, field_ref):
            evidence.append("ledger")
        if member and _member_in_text(member, source_text):
            evidence.append("slice")
        supported = "ledger" in evidence and ("slice" in evidence or "field_clue" in evidence)
        reason = "supported" if supported else "field_not_grounded_in_slice_and_ledger"
        per_term.append({
            "field_ref": field_ref,
            "supported": supported,
            "evidence": evidence,
            "reason": reason,
        })
    passed = all(row["supported"] for row in per_term) if per_term else bool(predicate.get("abstain", False))
    return {"passed": passed, "per_term": per_term}


def _user_input_tokens(text: str) -> list[str]:
    lower = text.lower()
    hits = []
    for token in _SETTABLE_PARAMS:
        if "->" in token:
            found = token in lower
        else:
            found = bool(re.search(rf"(?<![a-z0-9_]){re.escape(token)}(?![a-z0-9_])", lower))
        if found and token not in hits:
            hits.append(token)
    return hits


def validate_synthesizability(predicate: dict, bundle: dict | None = None):
    """Validate whether terms have a grounded construction path.

    The legacy no-bundle form returns the original list shape. Passing a bundle
    enables the stricter, auditable result used by the multi-model guard.
    """
    if bundle is None:
        out = []
        for t in predicate.get("terms", []):
            if t.get("class") in ("activation", "param_align"):
                hay = (t.get("relation", "") + " " + t.get("align_target", "")).lower()
                ok = any(p in hay for p in _SETTABLE_PARAMS)
            else:
                ok = True
            out.append({"class": t.get("class"), "synthesizable": ok})
        return out

    out = []
    for t in predicate.get("terms", []):
        cls = t.get("class")
        field_ref = t.get("field_ref", "")
        has_write = _ledger_has_field(bundle, field_ref, writes_only=True)
        control_text = f"{t.get('relation', '')} {t.get('align_target', '')}"
        controls = _user_input_tokens(control_text)
        if not has_write:
            ok, reason = False, "missing_write_evidence"
        elif cls == "premise":
            ok, reason = True, "write_evidence"
        elif not controls:
            ok, reason = False, "missing_user_control_path"
        elif cls == "param_align" and not (t.get("align_target") or "").strip():
            ok, reason = False, "missing_align_target"
        else:
            ok, reason = True, "write_and_user_control_evidence"
        out.append({
            "class": cls,
            "field_ref": field_ref,
            "synthesizable": ok,
            "reason": reason,
            "user_control_tokens": controls,
        })
    passed = all(row["synthesizable"] for row in out) if out else bool(predicate.get("abstain", False))
    return {"passed": passed, "per_term": out}

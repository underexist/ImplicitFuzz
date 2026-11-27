"""Structured state-constraint handoff format (the ST arm).

One record per atomic constraint. The same field list is shown to the FT arm as a
*content checklist* (what to cover), so the arms differ in format, not in what is asked.
"""

from __future__ import annotations

import json
from typing import Any

CATEGORIES = [
    "config",        # CONFIG_* / sysctl / module param that must hold
    "entry",         # userspace entry point (syscall / ioctl / netlink msg / file op)
    "resource",      # an object/handle that must exist (fd, socket, map, device, mount)
    "object_state",  # a field/flag of a kernel object must have a value
    "value",         # an argument / input value requirement
    "ordering",      # A must happen before B / Nth call / repeated call
    "permission",    # capability / namespace / credential requirement
    "environment",   # device present, filesystem image, network iface, etc.
    "concurrency",   # race / parallel execution requirement
]
RELATIONS = ["==", "!=", "<", "<=", ">", ">=", "in", "not_in", "bit_set", "bit_clear",
             "non_null", "null", "exists", "happens_before", "other"]

CONSTRAINT_FIELDS = {
    "id": "Unique id, C1, C2, ...",
    "category": f"One of: {', '.join(CATEGORIES)}",
    "object": "Kernel object or interface the constraint is about, e.g. 'struct sock of the TCP socket fd'",
    "field": "Field / flag / argument path, e.g. 'sk->sk_state' (empty if not applicable)",
    "relation": f"One of: {', '.join(RELATIONS)}",
    "value": "Required value with symbolic name AND numeric value where known, e.g. 'TCP_LISTEN (10)'",
    "when": "The moment it must hold: location (file:line or function) and phase before/at/after, "
            "or relative to other constraints",
    "how_to_satisfy": "Concrete userspace action(s) that establish it (syscalls, args, ordering)",
    "syscalls": "List of syzkaller syscall names involved, e.g. ['listen', 'setsockopt$inet_tcp_int']",
    "evidence": "List of {file, line, code} from the kernel source that justify it",
    "depends_on": "List of constraint ids that must hold first",
    "confidence": "high | medium | low",
}

HANDOFF_SCHEMA_DOC = json.dumps({
    "target": "file:line (function)",
    "goal_restatement": "one sentence",
    "entry_points": ["syscall names that start the path"],
    "constraints": [{k: v for k, v in CONSTRAINT_FIELDS.items()}],
    "suggested_sequence": ["ordered high-level steps referencing constraint ids"],
    "open_questions": ["anything unresolved"],
}, indent=2)


class SchemaError(ValueError):
    pass


def validate_handoff(obj: Any) -> tuple[dict, list[str]]:
    """Validate and normalise a structured handoff. Returns (normalised, warnings).

    Raises SchemaError for problems the extractor must fix (fed back for a retry)."""
    if not isinstance(obj, dict):
        raise SchemaError("top level must be a JSON object")
    cons = obj.get("constraints")
    if not isinstance(cons, list) or not cons:
        raise SchemaError("'constraints' must be a non-empty list")
    warnings: list[str] = []
    ids: set[str] = set()
    norm = []
    for i, c in enumerate(cons):
        if not isinstance(c, dict):
            raise SchemaError(f"constraints[{i}] is not an object")
        cid = str(c.get("id") or f"C{i + 1}")
        if cid in ids:
            raise SchemaError(f"duplicate constraint id {cid}")
        ids.add(cid)
        cat = str(c.get("category", "")).strip()
        if cat not in CATEGORIES:
            warnings.append(f"{cid}: unknown category '{cat}' -> 'object_state'")
            cat = "object_state"
        rel = str(c.get("relation", "other")).strip()
        if rel not in RELATIONS:
            warnings.append(f"{cid}: unknown relation '{rel}' -> 'other'")
            rel = "other"
        for req in ("object", "how_to_satisfy"):
            if not str(c.get(req, "")).strip():
                raise SchemaError(f"{cid}: field '{req}' must not be empty")
        def as_list(v):
            if v is None or v == "":
                return []
            return v if isinstance(v, list) else [v]
        norm.append({
            "id": cid, "category": cat, "object": str(c.get("object", "")),
            "field": str(c.get("field", "") or ""), "relation": rel, "value": str(c.get("value", "") or ""),
            "when": c.get("when", "") if isinstance(c.get("when"), (str, dict)) else str(c.get("when")),
            "how_to_satisfy": str(c.get("how_to_satisfy", "")),
            "syscalls": [str(s) for s in as_list(c.get("syscalls"))],
            "evidence": as_list(c.get("evidence")),
            "depends_on": [str(s) for s in as_list(c.get("depends_on"))],
            "confidence": str(c.get("confidence", "medium")),
        })
    for c in norm:
        bad = [d for d in c["depends_on"] if d not in ids]
        if bad:
            warnings.append(f"{c['id']}: depends_on unknown ids {bad} (dropped)")
            c["depends_on"] = [d for d in c["depends_on"] if d in ids]
    out = {
        "target": str(obj.get("target", "")),
        "goal_restatement": str(obj.get("goal_restatement", "")),
        "entry_points": [str(s) for s in (obj.get("entry_points") or [])],
        "constraints": norm,
        "suggested_sequence": [str(s) for s in (obj.get("suggested_sequence") or [])],
        "open_questions": [str(s) for s in (obj.get("open_questions") or [])],
    }
    return out, warnings


def render_structured(h: dict) -> str:
    return json.dumps(h, indent=1, ensure_ascii=False)

#!/usr/bin/env python3
"""Classify non-renderable gate seeds by evidence and capability gaps."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from implicitfuzz.feedback.batch_eval import _gate_rows, _known_field  # noqa: E402
from implicitfuzz.feedback.unsupported import diagnose_unsupported  # noqa: E402


def diagnose(conn: sqlite3.Connection) -> dict:
    rows = []
    for gate in _gate_rows(conn):
        if _known_field(gate["gated_field_keys_json"]) is not None:
            continue
        diagnosis = diagnose_unsupported(conn, gate)
        rows.append(
            {
                "gate_seed_id": gate["id"],
                "gate_function": gate["function"],
                "branch_instruction_id": gate["branch_instruction_id"],
                **diagnosis,
            }
        )
    reasons = Counter(row["reason"] for row in rows)
    capabilities = Counter(row.get("capability") or "none" for row in rows)
    fields = Counter(row.get("field_ref") or "<none>" for row in rows)
    return {
        "total_unsupported": len(rows),
        "by_reason": dict(sorted(reasons.items())),
        "by_capability": dict(sorted(capabilities.items())),
        "top_fields": [
            {"field_ref": field, "gates": count}
            for field, count in fields.most_common(30)
        ],
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    result = diagnose(conn)
    output = Path(args.out)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, sort_keys=True))
    print(json.dumps({key: result[key] for key in ("total_unsupported", "by_reason", "by_capability")}, indent=2, sort_keys=True))
    print(f"wrote {output}", file=sys.stderr)


if __name__ == "__main__":
    main()

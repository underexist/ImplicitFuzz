#!/usr/bin/env python3
"""Evaluate automatic template coverage over all gate seeds in an evidence DB."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from implicitfuzz.feedback.batch_eval import build_batch_candidates, summarize_batch


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args(argv)
    conn = sqlite3.connect(args.db)
    try:
        rows = build_batch_candidates(conn, args.limit)
    finally:
        conn.close()
    payload = {"summary": summarize_batch(rows), "rows": rows}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(payload, indent=2, sort_keys=True))
    print(json.dumps(payload["summary"], indent=2, sort_keys=True))
    print(f"wrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

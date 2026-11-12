#!/usr/bin/env python3
"""Run the evidence-backed SeedPlan loop with the real executor."""

from __future__ import annotations

import argparse
import glob
import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "..", "src"))

from implicitfuzz.feedback.loop import run_fact_loop


def _paths(patterns):
    paths = []
    for pattern in patterns:
        paths.extend(sorted(glob.glob(pattern)) if any(ch in pattern for ch in "*?[") else [pattern])
    return paths


def run_candidates(db_path, candidate_paths, executor, kernel_identity, out_path):
    candidates = [json.load(open(path)) for path in _paths(candidate_paths)]
    conn = sqlite3.connect(db_path)
    try:
        view = run_fact_loop(candidates, conn, executor, kernel_identity)
    finally:
        conn.close()
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w") as fh:
        json.dump(view, fh, indent=2)
    return view


def main():
    from run_feedback_loop import _kernel_identity, make_executor

    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("candidates", nargs="+")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    view = run_candidates(
        args.db, args.candidates, make_executor(), _kernel_identity(), args.out
    )
    print(json.dumps(view, indent=2))
    print("\nwrote %s" % args.out, file=sys.stderr)


if __name__ == "__main__":
    main()

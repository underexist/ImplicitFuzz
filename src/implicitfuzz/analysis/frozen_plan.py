"""Validate and seal a human-reviewed list before paired retries."""
import json
import os
from tempfile import NamedTemporaryFile

from ..util import read_json, read_jsonl
from .evidence import fingerprint, summarize_evidence
from .review_protocol import intervention_kind, repair_material


def snapshot_inputs(out, pairs):
    snapshot = []
    for item in pairs:
        stem = f"{item['target']}__rep{item['rep']}.json"
        for path in (out / "extraction" / stem, out / "reverify" / ("ft__" + stem)):
            snapshot.append((path.relative_to(out).as_posix(), fingerprint(read_json(path))))
    return snapshot


def freeze_plan(out, plan_path, review_path):
    plan, reviews = read_json(plan_path), read_json(review_path)
    dest = out / "repair" / "frozen.json"
    if dest.exists():
        raise ValueError("a frozen plan already exists")
    if not isinstance(plan, list) or len(plan) > 12:
        raise ValueError("expected an approved list of at most 12 pairs")
    # Reject old outcomes as prospective data, including interrupted old runs.
    if any(p for d in ("results", "reverify", "programs", "transcripts") for arm in ("ftr", "ftx")
           for p in (out / d).glob(arm + "__*")) or any(
            r.get("arm") in ("ftr", "ftx") or str(r.get("task", "")).startswith(("ftr__", "ftx__"))
            for r in read_jsonl(out / "status.jsonl")):
        raise ValueError("repair data already exist; cannot freeze retrospectively")
    report = summarize_evidence(out, review_path, save=False)
    if report["review_hash"] != fingerprint(reviews):
        raise ValueError("review changed during validation")
    invalid = {(r["target"], r["rep"]) for r in report["tasks"] if r["arm"] == "ft" and r["status"] == "invalid"}
    material = repair_material(reviews.get("constraints", []))
    seen = set()
    for item in plan:
        key = item["target"], item["rep"]
        if key in seen or key not in invalid:
            raise ValueError(f"duplicate pair or FT not confirmed invalid: {key}")
        seen.add(key)
        if intervention_kind(item, material) is None:
            raise ValueError(f"unreviewed, missing or unclassified restoration: {key}")
        texts = [r["text"] for r in item["restored"]]
        if len(set(texts)) != len(texts):
            raise ValueError(f"duplicate restoration: {key}")
    kinds = [intervention_kind(item, material) for item in plan]
    payload = dict(plan=plan, kinds=kinds, review_hash=report["review_hash"], inputs=snapshot_inputs(out, plan))
    record = dict(payload=payload, digest=fingerprint(payload))
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=dest.parent) as f:
        json.dump(record, f, ensure_ascii=False, indent=2)
        f.flush()
        os.link(f.name, dest)  # atomic publication without replacing a concurrent freeze
    return dest


def read_frozen_manifest(out):
    path = out / "repair" / "frozen.json"
    if not path.exists():
        raise ValueError("freeze the reviewed repair plan before running")
    record = read_json(path)
    payload = record["payload"]
    if fingerprint(payload) != record["digest"]:
        raise ValueError("changed frozen plan")
    if fingerprint(snapshot_inputs(out, payload["plan"])) != fingerprint(payload["inputs"]):
        raise ValueError("changed frozen plan or source records")
    return payload

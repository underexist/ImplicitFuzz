"""Offline, reviewed evidence for the CSCWD tables. No execution or model calls."""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from ..util import read_json, read_jsonl, write_json


def fingerprint(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def task_key(row):
    return row["arm"], row["target"], row["rep"]


def replay_label(run, review):
    if not review:
        return "unknown"
    if review["run_hash"] != fingerprint(run):
        raise ValueError("replay review refers to a different record")
    label = review["label"]
    if label == "unknown":
        return label
    if label not in {"hit", "miss"} or not str(review.get("evidence") or "").strip():
        raise ValueError("expected hit/miss with a supporting log reference, or unknown")
    if not run.get("executed") or any(run.get(k) for k in ("vm_error", "parse_error", "probe_error")):
        return "unknown"
    if label == "miss":
        return "miss" if review.get("all_candidates_excluded") is True else "unknown"
    # Reviewers trace both observations independently in the archived evidence.
    if run.get("pc_hit") is not True or run.get("state_ok") is not True:
        return "unknown"
    pc, state = review.get("pc", {}), review.get("state", {})
    for field in ("call_instance", "object"):
        value = pc.get(field)
        if not isinstance(value, str) or not value.strip() or value != state.get(field):
            return "unknown"
    return "hit" if review.get("at_registered_time") is True else "unknown"


def provenance(out, reviews):
    counts = {arm: Counter() for arm in ("ft", "st")}
    seen = set()
    for r in reviews:
        key = r["target"], r["rep"], r["constraint"]
        if key in seen:
            raise ValueError(f"duplicate provenance review: {key}")
        seen.add(key)
        ex = read_json(out / "extraction" / f"{r['target']}__rep{r['rep']}.json")
        inputs = {k: ex.get(k) for k in ("transcript", "ft", "st")}
        if r["input_hash"] != fingerprint(inputs):
            raise ValueError(f"stale provenance review: {key}")
        source = r["source"]
        if source not in {"documented", "not_located", "unknown"}:
            raise ValueError(f"invalid source label: {source}")
        messages = ex.get("transcript") or []
        if source == "documented":
            i, quote = r["message"], r["quote"]
            if (type(i) is not int or not 0 <= i < len(messages) or not quote.strip()
                    or quote not in (messages[i].get("content") or "")):
                raise ValueError(f"pre-fork quote not found: {key}")
        if source == "not_located" and (not messages or r.get("complete_review") is not True):
            source = "unknown"
        for arm in counts:
            level = r[arm]
            if level not in {"full", "partial", "absent", "unknown"}:
                raise ValueError(f"invalid handoff label: {level}")
            if r.get("correct") is not True:
                counts[arm]["unverified_constraint"] += 1
            else:
                counts[arm][f"{source}/{level}"] += 1
    return counts


def summarize_evidence(out: Path, review_path: Path | None = None):
    """A missing review contributes unknown, never a legacy aggregate verdict."""
    if not any((out / k).exists() for k in ("status.jsonl", "results", "seedgen", "reverify", "extraction", "repair")):
        raise ValueError(f"no experiment records in {out}")
    reviews = read_json(review_path) if review_path else {}
    replay_reviews = {}
    for r in reviews.get("replays", []):
        key = (*task_key(r), r["index"])
        if type(r["index"]) is not int or r["index"] < 0 or key in replay_reviews:
            raise ValueError(f"invalid or duplicate replay index: {key}")
        replay_reviews[key] = r

    started = {task_key(r) for r in read_jsonl(out / "status.jsonl") if r.get("ev") == "start"}
    results = {}
    for p in sorted((out / "results").glob("*.json")):
        r = read_json(p)
        results[task_key(r)] = r
    sg = out / "seedgen" / "results.json"
    for r in read_json(sg) if sg.exists() else []:
        key = ("seedgen", r["target"], r["rep"])
        if key in results:
            raise ValueError(f"multiple SeedGen outcomes for {key}")
        results[key] = r
    replays = {}
    for p in sorted((out / "reverify").glob("*.json")):
        rv = read_json(p)
        replays[task_key(rv)] = rv["runs"]

    outcomes, run_index = {}, []
    for key in sorted(started | results.keys() | replays.keys()):
        runs = replays.get(key, [])
        labels = []
        for index, run in enumerate(runs):
            review = replay_reviews.pop((*key, index), None)
            label = replay_label(run, review)
            labels.append(label)
            run_index.append(dict(arm=key[0], target=key[1], rep=key[2], index=index,
                                  run_hash=fingerprint(run), label=label))
        r = results.get(key)
        if r is not None and r.get("stop_reason") == "budget:wall" and not r.get("final_program"):
            status = "timeout"
        elif r is not None and not r.get("final_program", r.get("seed_syz", "")):
            status = "no_output"
        elif not runs:
            status = "incomplete"
        elif len(runs) != 3:
            status = "unknown"
        elif labels.count("hit") >= 2:
            status = "valid"
        elif labels.count("miss") >= 2:
            status = "invalid"
        else:
            status = "unknown"
        outcomes[key] = status
    if replay_reviews:
        raise ValueError(f"review has no matching archived replay: {next(iter(replay_reviews))}")

    by_arm = defaultdict(Counter)
    for (arm, _, _), status in outcomes.items():
        by_arm[arm][status] += 1
    arms = {arm: dict(observed_started=sum(c.values()), outcomes=dict(c),
                      confirmed_rate=c["valid"] / sum(c.values())) for arm, c in by_arm.items()}
    audited = reviews.get("constraints", [])
    provenance_counts = provenance(out, audited)
    repair = repair_counts(out, audited, outcomes)
    inputs = []
    for p in sorted((out / "extraction").glob("*.json")):
        ex = read_json(p)
        inputs.append(dict(target=ex["target"], rep=ex["rep"],
                           input_hash=fingerprint({k: ex.get(k) for k in ("transcript", "ft", "st")})))
    report = dict(arms=arms, repair=repair,
                  provenance=provenance_counts,
                  reviewed_constraints=len(reviews.get("constraints", [])),
                  inputs=inputs, replays=run_index,
                  tasks=[dict(arm=a, target=t, rep=n, status=s) for (a, t, n), s in outcomes.items()])
    write_json(out / "analysis" / "evidence_summary.json", report)
    return report


def repair_counts(out, audited, outcomes):
    plan = out / "repair" / "plan.json"
    selections = {(r["target"], r["rep"]): r for r in read_json(plan)} if plan.exists() else {}
    pairs = set(selections)
    pairs.update((t, n) for arm, t, n in outcomes if arm in {"ftr", "ftx"})
    documented = defaultdict(set)
    for r in audited:
        if r.get("correct") is True and r["source"] == "documented" and r["ft"] == "absent":
            documented[(r["target"], r["rep"])].add(r["constraint"])
    excluded = Counter()
    cells = dict.fromkeys(("both", "repair_only", "rerun_only", "neither", "incomplete"), 0)
    for t, n in pairs:
        if outcomes.get(("ft", t, n)) != "invalid":
            excluded["original_ft_not_confirmed_invalid"] += 1
            continue
        restored = selections.get((t, n), {}).get("restored", [])
        if not restored or any(item["text"] not in documented[t, n] for item in restored):
            excluded["restored_constraints_unverified"] += 1
            continue
        a, b = (outcomes.get((arm, t, n), "incomplete") for arm in ("ftr", "ftx"))
        if "incomplete" in (a, b):
            cells["incomplete"] += 1
        else:
            cell = {(True, True): "both", (True, False): "repair_only",
                    (False, True): "rerun_only", (False, False): "neither"}[a == "valid", b == "valid"]
            cells[cell] += 1
    completed = sum(cells.values()) - cells["incomplete"]
    gain = (cells["repair_only"] - cells["rerun_only"]) / completed if completed else None
    return dict(cells, net_gain=gain, completed=completed, observed_pairs=len(pairs), excluded=dict(excluded))

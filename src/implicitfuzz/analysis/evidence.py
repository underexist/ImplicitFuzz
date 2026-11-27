"""Offline, reviewed evidence for the CSCWD tables. No execution or model calls."""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from .review_protocol import (ArchiveCitations, constraint_kind, intervention_kind, paired_table,
                              repair_material, target_tables)
from .stats import mcnemar_exact
from ..run_compat import method_counts, record_evaluable, reverify_runs_evaluable
from ..util import read_json, read_jsonl, write_json


def fingerprint(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def task_key(row):
    return row["arm"], row["target"], row["rep"]


def replay_label(run, review, citations=None):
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
        if review.get("all_candidates_excluded") is True and citations and citations.verified(review.get("exclusion_ref")):
            return "miss"
        return "unknown"
    # Reviewers trace both observations independently in the archived evidence.
    if run.get("pc_hit") is not True or run.get("state_ok") is not True:
        return "unknown"
    pc, state = review.get("pc", {}), review.get("state", {})
    for field in ("call_instance", "object"):
        value = pc.get(field)
        if not isinstance(value, str) or not value.strip() or value != state.get(field):
            return "unknown"
    if not citations or not all(citations.verified(ev.get("ref")) for ev in (pc, state)):
        return "unknown"
    return "hit" if review.get("at_registered_time") is True else "unknown"


def provenance(out, reviews):
    counts = {arm: Counter() for arm in ("ft", "st")}
    by_kind = defaultdict(lambda: {"ft": Counter(), "st": Counter()})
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
        kind = constraint_kind(r)
        for arm in counts:
            level = r[arm]
            if level not in {"full", "partial", "absent", "unknown"}:
                raise ValueError(f"invalid handoff label: {level}")
            if r.get("correct") is not True:
                bucket = "unverified_constraint"
            else:
                bucket = f"{source}/{level}"
            counts[arm][bucket] += 1
            by_kind[kind][arm][bucket] += 1
    return counts, dict(by_kind)


def summarize_evidence(out: Path, review_path: Path | None = None, strata_path: Path | None = None, *, save=True):
    """A missing review contributes unknown, never a legacy aggregate verdict."""
    if not any((out / k).exists() for k in ("status.jsonl", "results", "seedgen", "reverify", "extraction", "repair")):
        raise ValueError(f"no experiment records in {out}")
    reviews = read_json(review_path) if review_path else {}
    if review_path and not any(reviews.get(k) for k in ("constraints", "replays", "first_candidates")):
        raise ValueError("empty review file; use evidence-only to build an index")
    citations = ArchiveCitations(out)
    register = read_json(strata_path) if strata_path else {}
    first_reviews = {}
    for r in reviews.get("first_candidates", []):
        key = task_key(r)
        if key in first_reviews:
            raise ValueError(f"duplicate first candidate: {key}")
        first_reviews[key] = r
    first_index, first_final = [], defaultdict(Counter)
    pc_state = defaultdict(Counter)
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
            label = replay_label(run, review, citations)
            labels.append(label)
            if run.get("executed") and run.get("pc_hit") is True:
                pc_state[key[0]][label] += 1
            run_index.append(dict(arm=key[0], target=key[1], rep=key[2], index=index,
                                  run_hash=fingerprint(run), label=label))
        r = results.get(key)
        generation_evaluable = bool(r is not None and record_evaluable(r))
        reverify_evaluable = reverify_runs_evaluable(runs)
        if r is not None and not generation_evaluable:
            status = "infra_fault"
        elif r is not None and r.get("stop_reason") == "budget:wall" and not r.get("final_program"):
            status = "timeout"
        elif r is not None and not r.get("final_program", r.get("seed_syz", "")):
            status = "no_output"
        elif not runs:
            status = "incomplete"
        elif not reverify_evaluable:
            # Generation was evaluable, but every reverify run lacked execution
            # evidence (for example all vm_error). Not a method "neither".
            status = "reverify_unevaluable"
        elif len(runs) != 3:
            status = "unknown"
        elif labels.count("hit") >= 2:
            status = "valid"
        elif labels.count("miss") >= 2:
            status = "invalid"
        else:
            status = "unknown"
        outcomes[key] = status
        if key[0] in ("ft", "st"):
            first = next(iter((r or {}).get("executions", [])), None)
            first_label = "unknown"
            if first and isinstance(first.get("oracle"), dict):
                vote = first_reviews.pop(key, None)
                if vote and vote.get("program_id") != first["id"]:
                    raise ValueError(f"first candidate program mismatch: {key}")
                first_label = replay_label(first["oracle"], vote, citations)
                first_index.append(dict(arm=key[0], target=key[1], rep=key[2], program_id=first["id"],
                                        run_hash=fingerprint(first["oracle"]), label=first_label))
            last_label = labels[0] if labels else "unknown"
            first_final[key[0]][f"{first_label}/{last_label}"] += 1
    if first_reviews:
        raise ValueError(f"no archived first candidate: {next(iter(first_reviews))}")
    if replay_reviews:
        raise ValueError(f"review has no matching archived replay: {next(iter(replay_reviews))}")

    by_arm = defaultdict(Counter)
    for (arm, _, _), status in outcomes.items():
        by_arm[arm][status] += 1
    NON_EVALUABLE = {"infra_fault", "reverify_unevaluable"}

    def _arm_entry(c):
        planned = sum(c.values())
        evaluable = sum(v for k, v in c.items() if k not in NON_EVALUABLE)
        success = c["valid"]
        return dict(
            observed_started=planned,
            outcomes=dict(c),
            **method_counts(planned, evaluable, success),
        )

    arms = {arm: _arm_entry(c) for arm, c in by_arm.items()}
    audited = reviews.get("constraints", [])
    provenance_counts, by_kind = provenance(out, audited)
    repair = repair_counts(out, audited, outcomes)
    inputs = []
    for p in sorted((out / "extraction").glob("*.json")):
        ex = read_json(p)
        inputs.append(dict(target=ex["target"], rep=ex["rep"],
                           input_hash=fingerprint({k: ex.get(k) for k in ("transcript", "ft", "st")})))
    method_outcomes = {k: s for k, s in outcomes.items()
                       if s not in ("infra_fault", "reverify_unevaluable")}
    infra_faults = [dict(arm=a, target=t, rep=n) for (a, t, n), s in outcomes.items() if s == "infra_fault"]
    reverify_unevaluable = [dict(arm=a, target=t, rep=n)
                            for (a, t, n), s in outcomes.items() if s == "reverify_unevaluable"]
    report = dict(arms=arms, repair=repair, ft_st=paired_table(method_outcomes),
                  ft_st_by_target_stratum=target_tables(method_outcomes, register),
                  infra_faults=infra_faults,
                  reverify_unevaluable=reverify_unevaluable,
                  target_register_hash=fingerprint(register) if strata_path else None,
                  review_hash=fingerprint(reviews) if review_path else None,
                  pc_reached_replays_by_state=dict(pc_state),
                  first_candidates=first_index, first_vs_final_single_observation=dict(first_final),
                  provenance_by_kind=by_kind,
                  provenance=provenance_counts,
                  reviewed_constraints=len(reviews.get("constraints", [])),
                  inputs=inputs, replays=run_index,
                  tasks=[dict(arm=a, target=t, rep=n, status=s) for (a, t, n), s in outcomes.items()])
    if save:
        filename = "evidence_summary.json" if review_path else "evidence_index.json"
        write_json(out / "analysis" / filename, report)
    return report


def repair_counts(out, audited, outcomes):
    plan = out / "repair" / "plan.json"
    frozen_kinds = {}
    if (out / "repair" / "frozen.json").exists():
        from .frozen_plan import read_frozen_manifest
        manifest = read_frozen_manifest(out)
        selected = manifest["plan"]
        frozen_kinds = {(r["target"], r["rep"]): k for r, k in zip(selected, manifest["kinds"], strict=True)}
        plan_source = "prospective"
    else:
        selected = read_json(plan) if plan.exists() else []
        plan_source = "historical_unfrozen"
    selections = {(r["target"], r["rep"]): r for r in selected}
    pairs = set(selections)
    pairs.update((t, n) for arm, t, n in outcomes if arm in {"ftr", "ftx"})
    material = repair_material(audited)
    secondary = defaultdict(Counter)
    excluded = Counter()
    cells = dict.fromkeys(("both", "repair_only", "rerun_only", "neither", "incomplete", "reverify_unevaluable"), 0)
    for t, n in pairs:
        if outcomes.get(("ft", t, n)) != "invalid":
            excluded["original_ft_not_confirmed_invalid"] += 1
            continue
        item = selections.get((t, n))
        kind = intervention_kind(item, material) if item else None
        if (t, n) in frozen_kinds and kind != frozen_kinds[t, n]:
            excluded["review_disagrees_with_freeze"] += 1
            continue
        if kind is None:
            excluded["restored_constraints_unverified"] += 1
            continue
        a, b = (outcomes.get((arm, t, n), "incomplete") for arm in ("ftr", "ftx"))
        if "incomplete" in (a, b):
            cell = "incomplete"
        elif "reverify_unevaluable" in (a, b) or "infra_fault" in (a, b):
            cell = "reverify_unevaluable"
        else:
            cell = {(True, True): "both", (True, False): "repair_only",
                    (False, True): "rerun_only", (False, False): "neither"}[a == "valid", b == "valid"]
        if kind == "necessary":
            cells[cell] += 1
        else:
            secondary[kind][cell] += 1
    completed = sum(cells.values()) - cells["incomplete"] - cells["reverify_unevaluable"]
    gain = (cells["repair_only"] - cells["rerun_only"]) / completed if completed else None
    return dict(cells, plan_source=plan_source, net_gain=gain, completed=completed, observed_pairs=len(pairs), excluded=dict(excluded),
                secondary_by_kind=dict(secondary),
                exact_mcnemar_p=mcnemar_exact(cells["repair_only"], cells["rerun_only"]) if completed else None)

"""Aggregate metrics and tests (stdlib only; matplotlib optional for figures).

Primary outcome: valid seed = final submitted program satisfies the goal (target
line covered AND probe predicate true) in a majority of re-verification runs.
"""

from __future__ import annotations

import csv
import math
import random
from collections import defaultdict
from pathlib import Path

from ..run_compat import method_counts, record_evaluable, reverify_runs_evaluable
from ..util import read_json, write_json

CATS = ["config", "entry", "resource", "object_state", "value", "ordering", "permission", "environment",
        "concurrency"]


# --------------------------------------------------------------------------- tests
def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value; b = A ok & B fail, c = A fail & B ok."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    p = sum(math.comb(n, i) for i in range(0, k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def fisher_exact(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher exact test for [[a, b], [c, d]]."""
    n = a + b + c + d
    r1, c1 = a + b, a + c

    def p_of(x):
        return math.comb(c1, x) * math.comb(n - c1, r1 - x) / math.comb(n, r1)
    p0 = p_of(a)
    lo, hi = max(0, r1 + c1 - n), min(r1, c1)
    return min(1.0, sum(p_of(x) for x in range(lo, hi + 1) if p_of(x) <= p0 * (1 + 1e-9)))


def cluster_bootstrap_ci(values_by_target: dict[str, list[float]], iters: int = 5000, seed: int = 0):
    """95% CI of the mean, resampling targets (reps of a target are correlated)."""
    keys = list(values_by_target)
    if not keys:
        return (float("nan"), float("nan"))
    rnd = random.Random(seed)
    means = []
    for _ in range(iters):
        sample = [v for k in (rnd.choice(keys) for _ in keys) for v in values_by_target[k]]
        means.append(sum(sample) / len(sample) if sample else 0.0)
    means.sort()
    return (means[int(0.025 * iters)], means[int(0.975 * iters) - 1])


def mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else float("nan")


def median(xs):
    xs = sorted(xs)
    if not xs:
        return float("nan")
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


# --------------------------------------------------------------------------- loading
def load_outcomes(out: Path) -> dict[tuple[str, str, int], dict]:
    """(arm, target, rep) -> outcome row combining online results, seedgen output and reverify."""
    rows: dict[tuple[str, str, int], dict] = {}
    for p in (out / "results").glob("*.json"):
        r = read_json(p)
        rows[(r["arm"], r["target"], r["rep"])] = {
            "arm": r["arm"], "target": r["target"], "rep": r["rep"],
            "online_any_goal": r["any_goal_ok"], "online_any_pc": r["any_pc_hit"],
            "final_online_goal": bool(r["final_online"] and r["final_online"]["goal_ok"]),
            "give_up": r["give_up"], "tokens": r["budget"]["tokens"], "wall": r["budget"]["elapsed"],
            "executions": r["n_executions"], "parse_errors": r["n_parse_errors"],
            "tokens_to_goal": (r["first_goal"] or {}).get("tokens"), "time_to_goal": (r["first_goal"] or {}).get("t"),
            "tokens_by_role": r["budget"]["tokens_by_role"], "stop": r["stop_reason"],
            "verifier_false_pos": sum(1 for e in r["executions"]
                                      if e["verifier_goal_satisfied"] is True and not e["oracle"]["goal_ok"]),
            "verifier_false_neg": sum(1 for e in r["executions"]
                                      if e["verifier_goal_satisfied"] is False and e["oracle"]["goal_ok"]),
            "kernel_warnings": sorted({w for e in r["executions"] for w in e["kernel_warnings"]}),
            "generation_evaluable": record_evaluable(r),
        }
    sgp = out / "seedgen" / "results.json"
    if sgp.exists():
        for r in read_json(sgp):
            rows[("seedgen", r["target"], r["rep"])] = {
                "arm": "seedgen", "target": r["target"], "rep": r["rep"], "seedgen_pc_success": r.get("pc_success"),
                "give_up": r.get("give_up"), "tokens": r.get("tokens"), "wall": r.get("duration_s"),
                "error": r.get("error"), "generation_evaluable": record_evaluable(r)}
    for p in (out / "reverify").glob("*.json"):
        rv = read_json(p)
        key = (rv["arm"], rv["target"], rv["rep"])
        if key in rows:
            runs = rv.get("runs") or []
            rev_ok = reverify_runs_evaluable(runs)
            rows[key].update({
                "reverified": True,
                "reverify_evaluable": rev_ok,
                "reverify_runs": len(runs),
                "valid_seed": rv.get("goal_ok_majority") if rev_ok else None,
                "pc_valid": rv.get("pc_hit_majority") if rev_ok else None,
                "valid_any": rv.get("goal_ok_any") if rev_ok else None,
            })
    return rows


# --------------------------------------------------------------------------- summary
def summarize(cfg) -> dict:
    out = cfg.out
    rows = load_outcomes(out)
    order = ["ft", "st", "seedgen", "ftx", "ftr"]
    arms = sorted({k[0] for k in rows}, key=lambda a: order.index(a) if a in order else 9)
    summary: dict = {"arms": {}, "tests": {}, "omission": {}, "n_rows": len(rows)}
    for arm in arms:
        rs = [r for k, r in rows.items() if k[0] == arm]
        ev = [r for r in rs if r.get("generation_evaluable") is not False and r.get("reverify_evaluable")]
        by_t: dict[str, list[float]] = defaultdict(list)
        for r in ev:
            by_t[r["target"]].append(1.0 if r.get("valid_seed") else 0.0)
        counts = method_counts(len(rs), len(ev), sum(1 for r in ev if r.get("valid_seed")))
        rv = [r for r in rs if r.get("reverified")]
        summary["arms"][arm] = {
            "tasks": len(rs), "reverified": len(rv),
            **counts,
            "valid_seed_ci95": cluster_bootstrap_ci(by_t) if len(by_t) >= 1 else None,
            "pc_valid_rate": mean(r["pc_valid"] for r in ev) if ev else None,
            "targets_solved_any_rep": sum(1 for t, v in by_t.items() if any(v)),
            "targets_total": len({r["target"] for r in rs}),
            "online_any_goal_rate": mean(r["online_any_goal"] for r in rs if "online_any_goal" in r),
            "seedgen_reported_pc_success": mean(r["seedgen_pc_success"] for r in rs if "seedgen_pc_success" in r),
            "give_up_rate": mean(bool(r.get("give_up")) for r in rs),
            "tokens_median": median([r["tokens"] for r in rs if r.get("tokens")]),
            "wall_median_s": median([r["wall"] for r in rs if r.get("wall")]),
            "executions_mean": mean(r["executions"] for r in rs if "executions" in r),
            "tokens_to_goal_median": median([r["tokens_to_goal"] for r in rs if r.get("tokens_to_goal")]),
            "verifier_false_pos_total": sum(r.get("verifier_false_pos", 0) for r in rs),
            "verifier_false_neg_total": sum(r.get("verifier_false_neg", 0) for r in rs),
            "kernel_warnings": sorted({w for r in rs for w in r.get("kernel_warnings", [])})[:50],
        }
    # paired tests on (target, rep)
    def paired(a1, a2, key="valid_seed"):
        b = c = both = neither = 0
        for (arm, t, rep), r in rows.items():
            if arm != a1 or (a2, t, rep) not in rows:
                continue
            r2 = rows[(a2, t, rep)]
            if not (r.get("reverify_evaluable") and r2.get("reverify_evaluable")):
                continue
            if r.get("generation_evaluable") is False or r2.get("generation_evaluable") is False:
                continue
            x, y = bool(r.get(key)), bool(r2.get(key))
            both += x and y
            neither += (not x) and (not y)
            b += x and not y
            c += (not x) and y
        return {"both": both, "neither": neither, f"{a1}_only": b, f"{a2}_only": c, "n": both + neither + b + c,
                "mcnemar_p": mcnemar_exact(b, c)}
    for a1, a2 in (("st", "ft"), ("st", "seedgen"), ("ft", "seedgen"), ("ftr", "ftx")):
        if a1 in arms and a2 in arms:
            summary["tests"][f"{a1}_vs_{a2}"] = {"valid_seed": paired(a1, a2),
                                                  "pc_valid": paired(a1, a2, "pc_valid")}
    summary["omission"] = omission_summary(out, rows)
    summary["repair"] = repair_summary(out, rows)
    write_json(out / "analysis" / "summary.json", summary)
    write_tables(out, rows, summary)
    try:
        plot(out, rows, summary)
    except Exception as e:  # noqa: BLE001 - figures are optional
        print(f"(figures skipped: {e})")
    return summary


def omission_summary(out: Path, rows) -> dict:
    files = sorted((out / "analysis" / "omission").glob("*.json"))
    if not files:
        return {}
    per_arm = defaultdict(lambda: {"full": 0, "partial": 0, "absent": 0})
    per_arm_cat = defaultdict(lambda: defaultdict(lambda: {"n": 0, "absent": 0, "partial": 0}))
    exec_arm = defaultdict(lambda: {"satisfied": 0, "violated": 0, "unknown": 0})
    # link: does omitting a constraint in the handoff relate to failing to satisfy it / to seed failure?
    link = defaultdict(lambda: {"absent_violated": 0, "absent_satisfied": 0, "present_violated": 0,
                                "present_satisfied": 0})
    by_absent = defaultdict(lambda: defaultdict(list))  # arm -> #absent bucket -> [valid]
    ref_sizes = []
    for p in files:
        row = read_json(p)
        refs = {r["id"]: r for r in row["reference"]}
        ref_sizes.append(len(refs))
        for arm, m in row["match"].items():
            n_abs = 0
            for rid, v in m.items():
                st = v.get("status", "absent")
                st = st if st in ("full", "partial", "absent") else "absent"
                per_arm[arm][st] += 1
                cat = refs[rid].get("category", "other")
                per_arm_cat[arm][cat]["n"] += 1
                if st != "full":
                    per_arm_cat[arm][cat][st] += 1
                n_abs += st == "absent"
                ex = row.get("exec", {}).get(arm, {}).get(rid)
                if ex:
                    es = ex.get("status", "unknown")
                    exec_arm[arm][es if es in exec_arm[arm] else "unknown"] += 1
                    if es in ("violated", "satisfied"):
                        link[arm][f"{'absent' if st == 'absent' else 'present'}_{es}"] += 1
            o = rows.get((arm, row["target"], row["rep"]))
            if o and o.get("reverified"):
                bucket = "0" if n_abs == 0 else ("1-2" if n_abs <= 2 else ">=3")
                by_absent[arm][bucket].append(1.0 if o["valid_seed"] else 0.0)
    res = {"reference_size_mean": mean(ref_sizes), "per_arm": {}, "per_category": {}, "exec_level": {},
           "omission_vs_satisfaction": {}, "valid_rate_by_absent_count": {}}
    for arm, d in per_arm.items():
        n = sum(d.values())
        res["per_arm"][arm] = {**d, "n": n, "absent_rate": d["absent"] / n if n else float("nan"),
                               "not_full_rate": (d["absent"] + d["partial"]) / n if n else float("nan")}
        res["per_category"][arm] = {c: {**v, "absent_rate": v["absent"] / v["n"] if v["n"] else float("nan")}
                                    for c, v in per_arm_cat[arm].items()}
        res["exec_level"][arm] = dict(exec_arm[arm])
        lk = link[arm]
        a, b, c, d2 = (lk["absent_violated"], lk["absent_satisfied"], lk["present_violated"],
                       lk["present_satisfied"])
        res["omission_vs_satisfaction"][arm] = {**lk, "fisher_p": fisher_exact(a, b, c, d2) if a + b + c + d2 else 1.0,
                                                "p_violated_if_absent": a / (a + b) if a + b else float("nan"),
                                                "p_violated_if_present": c / (c + d2) if c + d2 else float("nan")}
        res["valid_rate_by_absent_count"][arm] = {k: {"n": len(v), "valid_rate": mean(v)}
                                                 for k, v in sorted(by_absent[arm].items())}
    # paired omission comparison st vs ft per reference constraint
    if "st" in per_arm and "ft" in per_arm:
        b = c = 0
        for p in files:
            row = read_json(p)
            for rid in row["match"].get("st", {}):
                s_abs = row["match"]["st"][rid].get("status") == "absent"
                f_abs = row["match"].get("ft", {}).get(rid, {}).get("status") == "absent"
                b += (not s_abs) and f_abs
                c += s_abs and not f_abs
        res["paired_st_vs_ft"] = {"st_has_ft_absent": b, "ft_has_st_absent": c, "mcnemar_p": mcnemar_exact(b, c)}
    res["length"] = length_summary(files)
    res["gold"] = gold_summary(files)
    return res


def spearman(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 3:
        return float("nan")

    def ranks(v):
        order = sorted(range(n), key=lambda i: v[i])
        r = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r
    rx, ry = ranks(xs), ranks(ys)
    mx, my = mean(rx), mean(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    vx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    vy = math.sqrt(sum((b - my) ** 2 for b in ry))
    return cov / (vx * vy) if vx and vy else float("nan")


def length_summary(files) -> dict:
    """Is the ST advantage just 'more text'? Content length per arm, length-vs-omission correlation,
    and the ST-FT omission difference within pairs where FT is at least as long as ST."""
    per_arm = defaultdict(lambda: {"chars": [], "absent_rate": []})
    strata = {"ft_longer_or_equal": [], "ft_shorter": []}  # (st_absent_rate - ft_absent_rate)
    for p in files:
        row = read_json(p)
        cc = row.get("content_chars") or row.get("handoff_chars") or {}
        rates = {}
        for arm, m in row["match"].items():
            n = len(m)
            if not n:
                continue
            rates[arm] = sum(v.get("status") == "absent" for v in m.values()) / n
            per_arm[arm]["chars"].append(cc.get(arm, 0))
            per_arm[arm]["absent_rate"].append(rates[arm])
        if "st" in rates and "ft" in rates and cc.get("st"):
            key = "ft_longer_or_equal" if cc.get("ft", 0) >= cc["st"] else "ft_shorter"
            strata[key].append(rates["st"] - rates["ft"])
    out = {"per_arm": {}, "paired_by_length": {}}
    for arm, d in per_arm.items():
        out["per_arm"][arm] = {"median_content_chars": median(d["chars"]),
                               "spearman_length_vs_absent": spearman(d["chars"], d["absent_rate"])}
    for k, v in strata.items():
        out["paired_by_length"][k] = {"n_pairs": len(v), "mean_st_minus_ft_absent_rate": mean(v)}
    return out


def gold_summary(files) -> dict:
    """Absolute omission against human-written gold constraints (calibration subset)."""
    per_arm = defaultdict(lambda: {"full": 0, "partial": 0, "absent": 0})
    n_rows = 0
    for p in files:
        row = read_json(p)
        if not row.get("gold_match"):
            continue
        n_rows += 1
        for arm, m in row["gold_match"].items():
            for v in m.values():
                st = v.get("status", "absent")
                per_arm[arm][st if st in ("full", "partial", "absent") else "absent"] += 1
    res = {"n_target_reps": n_rows, "per_arm": {}}
    for arm, d in per_arm.items():
        n = sum(d.values())
        res["per_arm"][arm] = {**d, "n": n, "absent_rate": d["absent"] / n if n else float("nan")}
    return res


def repair_summary(out: Path, rows) -> dict:
    """Paired comparison of the repair experiment (ftr: restored constraints, ftx: plain re-run)."""
    plan_p = out / "repair" / "plan.json"
    if (out / "repair/frozen.json").exists():
        from .frozen_plan import read_frozen_manifest
        plan = read_frozen_manifest(out)["plan"]
    elif plan_p.exists():
        plan = read_json(plan_p)
    else:
        return {}
    pairs = []
    for it in plan:
        a, b = rows.get(("ftr", it["target"], it["rep"])), rows.get(("ftx", it["target"], it["rep"]))
        if a and b and a.get("reverify_evaluable") and b.get("reverify_evaluable") \
                and a.get("generation_evaluable") is not False and b.get("generation_evaluable") is not False:
            pairs.append((bool(a.get("valid_seed")), bool(b.get("valid_seed")), it.get("st_valid", False),
                          len(it.get("restored_ids", []))))
    b = sum(1 for x, y, _, _ in pairs if x and not y)
    c = sum(1 for x, y, _, _ in pairs if y and not x)
    return {"planned": len(plan), "completed_pairs": len(pairs),
            "rescued_by_repair": sum(x for x, _, _, _ in pairs), "rescued_by_rerun": sum(y for _, y, _, _ in pairs),
            "repair_only": b, "rerun_only": c, "mcnemar_p": mcnemar_exact(b, c),
            "rescue_rate_repair": mean(x for x, _, _, _ in pairs), "rescue_rate_rerun": mean(y for _, y, _, _ in pairs),
            "mean_restored_constraints": mean(n for *_, n in pairs)}


def write_tables(out: Path, rows, summary) -> None:
    d = out / "analysis"
    d.mkdir(parents=True, exist_ok=True)
    keys = sorted({k for r in rows.values() for k in r if not isinstance(r[k], (dict, list))})
    with open(d / "outcomes.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        for k in sorted(rows):
            w.writerow(rows[k])
    # per-target matrix (valid seeds out of reps)
    targets = sorted({k[1] for k in rows})
    arms = list(summary["arms"])
    with open(d / "per_target.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["target"] + [f"{a}_valid" for a in arms] + [f"{a}_pc" for a in arms])
        for t in targets:
            vals, pcs = [], []
            for a in arms:
                rs = [r for k, r in rows.items() if k[0] == a and k[1] == t and r.get("reverify_evaluable")]
                vals.append(f"{sum(bool(r['valid_seed']) for r in rs)}/{len(rs)}")
                pcs.append(f"{sum(bool(r['pc_valid']) for r in rs)}/{len(rs)}")
            w.writerow([t] + vals + pcs)


def plot(out: Path, rows, summary) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    d = out / "analysis"
    arms = list(summary["arms"])
    # success vs token budget (anytime curve): fraction of tasks whose first goal-satisfying execution
    # happened within x tokens (own arms; online oracle)
    fig, ax = plt.subplots(figsize=(4.2, 3))
    for arm in [a for a in arms if a != "seedgen"]:
        rs = [r for k, r in rows.items() if k[0] == arm]
        if not rs:
            continue
        xs = sorted(r["tokens_to_goal"] for r in rs if r.get("tokens_to_goal"))
        n = len(rs)
        ax.step([0] + xs, [0] + [(i + 1) / n for i in range(len(xs))], where="post",
                label={"ft": "free-text handoff", "st": "structured handoff"}.get(arm, arm))
    ax.set_xlabel("tokens spent")
    ax.set_ylabel("tasks with a goal-satisfying execution")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(d / "fig_success_vs_tokens.pdf")
    plt.close(fig)
    om = summary.get("omission", {}).get("per_category", {})
    if om:
        cats = [c for c in CATS if any(c in om[a] for a in om)]
        fig, ax = plt.subplots(figsize=(5.5, 3))
        width = 0.8 / max(1, len(om))
        for i, arm in enumerate(om):
            vals = [om[arm].get(c, {}).get("absent_rate", 0) or 0 for c in cats]
            ax.bar([j + i * width for j in range(len(cats))], vals, width, label=arm)
        ax.set_xticks([j + width * (len(om) - 1) / 2 for j in range(len(cats))])
        ax.set_xticklabels(cats, rotation=30, ha="right", fontsize=8)
        ax.set_ylabel("omission rate")
        ax.legend(fontsize=8)
        fig.tight_layout()
        fig.savefig(d / "fig_omission_by_category.pdf")
        plt.close(fig)

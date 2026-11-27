"""Markdown report from summary.json (tables ready to paste into the paper draft)."""

from __future__ import annotations

from pathlib import Path

NAMES = {"ft": "Free-text handoff", "st": "Structured handoff", "seedgen": "SeedGen (upstream)",
         "ftr": "FT + restored constraints (repair)", "ftx": "FT re-run (control)"}


def _pct(x) -> str:
    try:
        return "—" if x != x else f"{100 * x:.1f}%"  # NaN check
    except TypeError:
        return "—"


def _num(x, nd=0) -> str:
    try:
        return "—" if x != x else f"{x:,.{nd}f}"
    except TypeError:
        return "—"


def write_report(cfg, s: dict) -> Path:
    L = [f"# Results: {cfg.experiment.name}", "",
         "This report uses the legacy execution-wide oracle. For reviewed call/object/time evidence, "
         "use the separate offline evidence report (ifz analyze --evidence-only).", "",
         f"model `{cfg.llm.model}`, budget/task: {cfg.budget.tokens_per_task:,} tokens, "
         f"{cfg.budget.executions_per_task} executions, {cfg.budget.wall_seconds_per_task}s; "
         f"{cfg.experiment.reps} reps; valid seed = goal satisfied in a majority of "
         f"{cfg.experiment.reverify_runs} re-verification runs.", "",
         "## Table 1: Seed validity", "",
         "| Arm | Planned | Evaluable | Success | Valid seed | 95% CI (target-cluster bootstrap) | "
         "PC reached (reverify) | Targets solved (any rep) | Give-up | Median tokens | Median wall (s) |",
         "|---|---|---|---|---|---|---|---|---|---|---|"]
    for arm, a in s["arms"].items():
        ci = a.get("valid_seed_ci95")
        ci_s = "—" if not ci else f"[{_pct(ci[0])}, {_pct(ci[1])}]"
        L.append(f"| {NAMES.get(arm, arm)} | {a.get('planned', a['tasks'])} | {a.get('evaluable', '—')} | "
                 f"{a.get('success', '—')} | {_pct(a['valid_seed_rate'])} | "
                 f"{ci_s} | {_pct(a['pc_valid_rate'])} | "
                 f"{a['targets_solved_any_rep']}/{a['targets_total']} | {_pct(a['give_up_rate'])} | "
                 f"{_num(a['tokens_median'])} | {_num(a['wall_median_s'])} |")
    L += ["", "Paired tests on (target, rep), exact McNemar:", ""]
    for name, t in s.get("tests", {}).items():
        v = t["valid_seed"]
        keys = [k for k in v if k.endswith("_only")]
        L.append(f"- {name}: n={v['n']}, both={v['both']}, " + ", ".join(f"{k}={v[k]}" for k in keys)
                 + f", p={v['mcnemar_p']:.4f} (PC-only p={t['pc_valid']['mcnemar_p']:.4f})")
    om = s.get("omission") or {}
    if om:
        L += ["", "## Table 2: Constraint omission in handoffs", "",
              f"Reference set = de-duplicated union of ST and FT constraints (mean |R| = "
              f"{_num(om.get('reference_size_mean'), 1)}).", "",
              "| Handoff | Constraints judged | Full | Partial | Absent | Absent rate | Not-full rate |",
              "|---|---|---|---|---|---|---|"]
        for arm, d in om["per_arm"].items():
            L.append(f"| {NAMES.get(arm, arm)} | {d['n']} | {d['full']} | {d['partial']} | {d['absent']} | "
                     f"{_pct(d['absent_rate'])} | {_pct(d['not_full_rate'])} |")
        if "paired_st_vs_ft" in om:
            p = om["paired_st_vs_ft"]
            L.append(f"\nPaired per constraint: conveyed by ST but absent in FT = {p['st_has_ft_absent']}, "
                     f"the reverse = {p['ft_has_st_absent']}, McNemar p = {p['mcnemar_p']:.4f}")
        L += ["", "### Absent rate by constraint category", ""]
        cats = sorted({c for a in om["per_category"].values() for c in a})
        L.append("| Category | " + " | ".join(NAMES.get(a, a) for a in om["per_category"]) + " |")
        L.append("|---|" + "---|" * len(om["per_category"]))
        for c in cats:
            L.append(f"| {c} | " + " | ".join(
                f"{_pct(om['per_category'][a].get(c, {}).get('absent_rate', float('nan')))} "
                f"(n={om['per_category'][a].get(c, {}).get('n', 0)})" for a in om["per_category"]) + " |")
        L += ["", "## Table 3: Does omission matter?", "",
              "| Arm | P(violated in final seed &#124; absent in handoff) | P(violated &#124; present) | Fisher p | "
              "Valid rate when 0 / 1-2 / ≥3 constraints absent |", "|---|---|---|---|---|"]
        for arm, d in om["omission_vs_satisfaction"].items():
            b = om["valid_rate_by_absent_count"].get(arm, {})
            buckets = " / ".join(f"{_pct(b.get(k, {}).get('valid_rate', float('nan')))} (n={b.get(k, {}).get('n', 0)})"
                                 for k in ("0", "1-2", ">=3"))
            L.append(f"| {NAMES.get(arm, arm)} | {_pct(d['p_violated_if_absent'])} | "
                     f"{_pct(d['p_violated_if_present'])} | {d['fisher_p']:.4f} | {buckets} |")
    if om.get("length"):
        ln = om["length"]
        L += ["", "### Length control", "",
              "| Handoff | Median content chars | Spearman(length, absent rate) |", "|---|---|---|"]
        for arm, d in ln["per_arm"].items():
            L.append(f"| {NAMES.get(arm, arm)} | {_num(d['median_content_chars'])} | "
                     f"{_num(d['spearman_length_vs_absent'], 2)} |")
        for k, d in ln["paired_by_length"].items():
            L.append(f"\n- pairs with {k.replace('_', ' ')}: n={d['n_pairs']}, mean(ST absent rate - FT absent rate) = "
                     f"{_num(d['mean_st_minus_ft_absent_rate'], 3)}")
    if om.get("gold", {}).get("n_target_reps"):
        g = om["gold"]
        L += ["", f"### Calibration against human gold constraints ({g['n_target_reps']} target-reps)", "",
              "| Handoff | Gold constraints | Absent | Absent rate |", "|---|---|---|---|"]
        for arm, d in g["per_arm"].items():
            L.append(f"| {NAMES.get(arm, arm)} | {d['n']} | {d['absent']} | {_pct(d['absent_rate'])} |")
    rp = s.get("repair") or {}
    if rp.get("completed_pairs"):
        L += ["", "## Table 4: Repair experiment (restoring lost constraints)", "",
              f"{rp['completed_pairs']} FT failures re-run twice: with the missing reference constraints appended "
              f"(mean {_num(rp['mean_restored_constraints'], 1)} restored) vs. unchanged.", "",
              "| Condition | Rescued (valid seed) | Rescue rate |", "|---|---|---|",
              f"| FT + restored constraints | {rp['rescued_by_repair']} | {_pct(rp['rescue_rate_repair'])} |",
              f"| FT re-run (control) | {rp['rescued_by_rerun']} | {_pct(rp['rescue_rate_rerun'])} |",
              "", f"Discordant pairs: repair-only {rp['repair_only']}, rerun-only {rp['rerun_only']}, "
              f"exact McNemar p = {rp['mcnemar_p']:.4f}"]
    au = s.get("audit")
    if au:
        L += ["", "## Judge reliability (human audit)", "",
              f"n = {au['n']}; 3-way agreement {_pct(au['agreement_3way'])} (kappa {_num(au['kappa_3way'], 2)}); "
              f"absent-vs-present agreement {_pct(au['agreement_absent_vs_present'])} "
              f"(kappa {_num(au['kappa_absent_vs_present'], 2)})"]
    L += ["", "## Verifier reliability (online; ST only, the FT verifier answers in prose)", ""]
    for arm, a in s["arms"].items():
        if arm == "st":
            L.append(f"- {NAMES.get(arm, arm)}: verifier claimed success while oracle said no: "
                     f"{a['verifier_false_pos_total']}; missed a real success: {a['verifier_false_neg_total']}")
    warn = sorted({w for a in s["arms"].values() for w in a.get("kernel_warnings", [])})
    if warn:
        L += ["", "## Kernel reports seen during generation", ""] + [f"- `{w[:160]}`" for w in warn[:30]]
    path = Path(cfg.out) / "analysis" / "REPORT.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    return path

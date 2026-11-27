"""Command line entry point: `ifz <command> -c configs/experiment.yaml`."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

from .config import load_config
from .util import read_json


def _cfg(args):
    return load_config(args.config)


def cmd_check_env(args) -> int:
    from .llm import make_client
    from .oracle import probe_script
    from .probes import check_probe
    from .symbolize import Symbolizer
    from .targets import load_targets
    from .vm import make_executor, vm_indices

    cfg = _cfg(args)
    ok = True

    def report(good: bool, msg: str):
        nonlocal ok
        ok &= good
        print(("  [ok]   " if good else "  [FAIL] ") + msg)

    print("paths")
    def exists(p, *sub):
        return bool(p) and Path(p, *sub).exists()
    report(exists(cfg.kernel.src, "Makefile"), f"kernel.src = {cfg.kernel.src}")
    report(exists(cfg.kernel.vmlinux), f"kernel.vmlinux = {cfg.kernel.vmlinux}")
    report(exists(cfg.kernel.config), f"kernel.config = {cfg.kernel.config}")
    report(exists(cfg.syzkaller.dir, "sys", "linux"), f"syzkaller.dir = {cfg.syzkaller.dir}")
    report(exists(cfg.syzkaller.dir, "docs", "program_syntax.md"), "syzkaller docs/program_syntax.md (given to the generator)")
    report(shutil.which(cfg.kernel.addr2line) is not None, f"addr2line = {cfg.kernel.addr2line}")
    print("  [info] ripgrep: " + ("found" if shutil.which("rg") else "not found (falls back to grep, slower)"))

    print("targets")
    targets = []
    try:
        targets = load_targets(cfg.experiment.targets)
        report(True, f"{len(targets)} targets loaded from {cfg.experiment.targets}")
    except Exception as e:  # noqa: BLE001
        report(False, f"targets: {e}")
    for t in targets:
        f = Path(cfg.kernel.src, t.file)
        if not f.exists():
            report(False, f"{t.id}: {t.file} not found")
            continue
        lines = f.read_text(errors="replace").splitlines()
        report(0 < t.line <= len(lines), f"{t.id}: line {t.line}: {lines[t.line - 1].strip()[:80] if 0 < t.line <= len(lines) else '?'}")
        if t.function not in "\n".join(lines[max(0, t.line - 400):t.line]):
            report(False, f"{t.id}: function {t.function} not found above line {t.line}")
        for p in ([t.probe] if t.probe else []) + t.observe:
            for e in check_probe(p):
                report(False, f"{t.id}: {e}")

    if cfg.kernel.vmlinux and Path(cfg.kernel.vmlinux).exists():
        print("symbolizer")
        try:
            sym = Symbolizer(cfg.kernel.vmlinux, cfg.kernel.addr2line, cfg.kernel.src)
            import subprocess
            nm = subprocess.run(["nm", cfg.kernel.vmlinux], capture_output=True, text=True, timeout=300).stdout
            addr = next(int(ln.split()[0], 16) for ln in nm.splitlines() if ln.endswith(" T do_sys_open")
                        or ln.endswith(" T __x64_sys_getpid") or ln.endswith(" T do_sys_openat2"))
            fr = sym.symbolize([addr + 4])[addr + 4]
            report(bool(fr), f"addr2line resolves kernel PCs: {fr[:1]}")
        except Exception as e:  # noqa: BLE001
            report(False, f"symbolizer: {e}")
    else:
        sym = None

    if not args.skip_llm:
        print("llm")
        try:
            llm = make_client(cfg)
            r = llm.chat([{"role": "user", "content": "Reply with the word ok."}], None, max_tokens=64)
            report(True, f"{cfg.llm.model}: '{r.content.strip()[:40]}' ({r.total_tokens} tokens)")
            from .agent import obj_schema
            tool = {"type": "function", "function": {"name": "ping", "description": "call me",
                                                     "parameters": obj_schema({"x": {"type": "integer"}}, ["x"])}}
            r = llm.chat([{"role": "user", "content": "Call the ping tool with x=3."}], [tool], max_tokens=256)
            report(bool(r.tool_calls), f"tool calling works: {r.tool_calls[:1]}")
        except Exception as e:  # noqa: BLE001
            report(False, f"llm: {e}")

    print(f"vms (backend: {cfg.vm.backend})")
    idxs = vm_indices(cfg) if not args.vms else [int(x) for x in args.vms.split(",")]
    for i in idxs:
        ex = make_executor(cfg, i)
        if cfg.vm.backend == "qemu":
            print(f"  booting {ex.name} ...")
            if not ex.restart():
                report(False, f"{ex.name}: guest did not come up over ssh on port {ex.inst.port}; "
                              f"console tail:\n{ex.console_tail(1500)}")
                continue
        if not ex.alive():
            report(False, f"{ex.name}: ssh {ex.inst.user}@{ex.inst.host}:{ex.inst.port} unreachable")
            continue
        p = ex.shell(f"ls -l {cfg.vm.execprog} {cfg.vm.executor} >/dev/null && echo BIN_OK; "
                     f"{cfg.vm.bpftrace} --version 2>&1 | head -1; "
                     "[ -e /sys/kernel/debug/kcov ] && echo KCOV_OK; [ -e /sys/kernel/btf/vmlinux ] && echo BTF_OK; "
                     "cat /proc/cmdline", timeout=60)
        out = p.stdout
        report("BIN_OK" in out, f"{ex.name}: syz-execprog / syz-executor present")
        report("bpftrace" in out.lower(), f"{ex.name}: bpftrace runs: {[l for l in out.splitlines() if 'bpftrace' in l.lower()][:1]}")
        report("KCOV_OK" in out, f"{ex.name}: /sys/kernel/debug/kcov exists")
        report("BTF_OK" in out, f"{ex.name}: /sys/kernel/btf/vmlinux exists (needed for struct casts in probes)")
        if "nokaslr" not in p.stdout:
            print(f"         note: {ex.name} kernel cmdline has no 'nokaslr' - make sure KASLR is off, "
                  f"otherwise KCOV PCs do not match vmlinux")
        res = ex.execute("getpid()\n", "")
        report(res.ok and bool(res.calls), f"{ex.name}: syz-execprog runs a program (calls={res.calls[:1]}, "
                                           f"pcs={sum(len(v) for v in res.cover.values())}) {res.vm_error or res.parse_error or res.stderr_tail[-300:]}"[:500])
        if i == idxs[0] and targets:
            for t in targets:
                if not (t.probe or t.observe):
                    continue
                r2 = ex.execute("getpid()\n", probe_script(t))
                report(r2.probe_ready, f"{ex.name}: probe of {t.id} attaches"
                       + (f" -> {r2.probe_error[-300:]}" if not r2.probe_ready else ""))
        if cfg.vm.backend == "qemu":
            ex.stop()
    print("\nRESULT:", "all checks passed" if ok else "some checks FAILED")
    return 0 if ok else 1


def cmd_run(args) -> int:
    from .llm import make_client
    from .run_compat import IncompatibleRunError
    from .runner import run_experiment
    from .vm import make_pool
    cfg = _cfg(args)
    llm = make_client(cfg)
    pool = make_pool(cfg, cfg.experiment.arms)
    try:
        return run_experiment(cfg, llm, pool, hours=args.hours,
                              only_targets=args.targets.split(",") if args.targets else None)
    except IncompatibleRunError as e:
        print(f"error: {e}")
        return 1


def cmd_reverify(args) -> int:
    from .runner import reverify
    from .vm import make_executor, vm_indices
    cfg = _cfg(args)
    idx = [int(x) for x in args.vms.split(",")] if args.vms else vm_indices(cfg)
    exes = [make_executor(cfg, i) for i in idx]
    reverify(cfg, exes, runs=args.runs)
    return 0


def cmd_seedgen(args) -> int:
    from . import seedgen_baseline as sg
    from .run_compat import seedgen_completion_errors
    cfg = _cfg(args)
    only_targets = args.targets.split(",") if getattr(args, "targets", "") else None
    only_reps = [int(r) for r in args.reps.split(",")] if args.reps else None
    if args.action == "prepare":
        sg.prepare(cfg, only_targets=only_targets, only_reps=only_reps)
        return 0
    if args.action == "run":
        return sg.run(cfg, hours=args.hours, reps=only_reps, only_targets=only_targets)
    if args.action == "collect":
        results = sg.collect(cfg, only_targets=only_targets, only_reps=only_reps)
        errors = seedgen_completion_errors(
            results,
            sg._selected_targets(cfg, only_targets),
            sg._selected_reps(cfg, only_reps),
        )
        return 1 if errors else 0
    if args.action == "print-cmd":
        for rep in sg._selected_reps(cfg, only_reps):
            print(" ".join(sg._cmd(cfg, rep)))
    return 0


def cmd_analyze(args) -> int:
    from .analysis.judges import export_audit_csv, run_omission_analysis, score_audit
    from .analysis.report import write_report
    from .analysis.stats import summarize
    from .llm import make_judge_client
    from .util import write_json
    cfg = _cfg(args)
    if args.evidence_only or args.evidence_reviews:
        from .analysis.evidence import summarize_evidence
        report = summarize_evidence(cfg.out, args.evidence_reviews, args.target_strata)
        print(json.dumps({"arms": report["arms"], "ft_st": report["ft_st"], "repair": report["repair"]}, indent=2))
        print(cfg.out / "analysis" / ("evidence_summary.json" if args.evidence_reviews else "evidence_index.json"))
        return 0
    if not args.skip_judge:
        run_omission_analysis(cfg, make_judge_client(cfg))
    s = summarize(cfg)
    if args.audit_score:
        s["audit"] = score_audit(args.audit_score)
        write_json(cfg.out / "analysis" / "summary.json", s)
    path = write_report(cfg, s)
    if args.audit:
        print("audit sample:", export_audit_csv(cfg))
    print(json.dumps(s["arms"], indent=1, default=str)[:4000])
    print(f"\nreport: {path}")
    return 0


def cmd_repair(args) -> int:
    from . import repair
    cfg = _cfg(args)
    if args.action == "freeze":
        from .analysis.frozen_plan import freeze_plan
        if not args.plan or not args.evidence_reviews:
            raise ValueError("freeze requires --plan and --evidence-reviews")
        print(freeze_plan(cfg.out, args.plan, args.evidence_reviews))
    elif args.action == "select":
        repair.select(cfg, max_tasks=args.max, include_partial=args.include_partial)
    else:
        from .analysis.frozen_plan import read_frozen_manifest
        read_frozen_manifest(cfg.out)
        from .llm import make_client
        from .vm import make_executor, vm_indices
        idx = [int(x) for x in args.vms.split(",")] if args.vms else vm_indices(cfg)
        exes = [make_executor(cfg, i) for i in idx]
        repair.run(cfg, make_client(cfg), exes, hours=args.hours)
    return 0


def cmd_status(args) -> int:
    cfg = _cfg(args)
    out = cfg.out
    from .targets import load_targets
    n_t = len(load_targets(cfg.experiment.targets))
    reps = cfg.experiment.reps
    ex = len(list((out / "extraction").glob("*.json")))
    print(f"extractions: {ex}/{n_t * reps}")
    c = Counter()
    goal = Counter()
    for p in (out / "results").glob("*.json"):
        r = read_json(p)
        c[r["arm"]] += 1
        goal[r["arm"]] += bool(r["any_goal_ok"])
    for arm in cfg.experiment.arms:
        print(f"{arm}: {c[arm]}/{n_t * reps} tasks done, online goal hit in {goal[arm]}")
    rv = len(list((out / "reverify").glob("*.json")))
    print(f"reverified seeds: {rv}")
    return 0


def cmd_probe_test(args) -> int:
    """Run one program with a target's probes on one VM and print the execution record."""
    from .oracle import build_record, judge, probe_script
    from .runner import make_symbolizer
    from .targets import load_targets
    from .vm import make_executor
    cfg = _cfg(args)
    t = {t.id: t for t in load_targets(cfg.experiment.targets)}[args.target]
    ex = make_executor(cfg, args.vm)
    if cfg.vm.backend == "qemu" and not ex.restart():
        print("guest did not boot:\n" + ex.console_tail())
        return 1
    prog = Path(args.program).read_text()
    print("--- bpftrace script ---\n" + probe_script(t))
    res = ex.execute(prog, probe_script(t))
    v = judge(t, res, make_symbolizer(cfg))
    print("--- record ---\n" + build_record(t, prog, res, v, cfg.kernel.src, True))
    print("--- oracle ---\n" + json.dumps(v.to_json(), indent=1))
    if res.probe_error:
        print("--- bpftrace error ---\n" + res.probe_error)
    return 0


def cmd_facts_targets(args) -> int:
    from .facts_targets import draft
    draft(args.facts, args.states, args.kernel_src, args.out, args.gold_dir)
    return 0


def cmd_dry_run(args) -> int:
    """End-to-end smoke test with a scripted LLM and a fake VM (no API key, no VMs)."""
    from .dryrun import dry_run
    d = Path(args.out or tempfile.mkdtemp(prefix="ifz-dry-"))
    dry_run(d)
    print(f"dry run OK; outputs in {d}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="ifz", description="ImplicitFuzz multi-agent handoff experiments")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        p = sub.add_parser(name, help=help_)
        p.set_defaults(fn=fn)
        if name not in ("dry-run", "facts-targets"):
            p.add_argument("-c", "--config", required=True)
        return p

    p = add("check-env", cmd_check_env, "validate paths, targets, LLM, VMs and probes")
    p.add_argument("--skip-llm", action="store_true")
    p.add_argument("--vms", default="", help="only check these VM indices (default: all)")
    p = add("run", cmd_run, "run the ft/st arms")
    p.add_argument("--hours", type=float, default=None, help="stop starting new tasks after this many hours")
    p.add_argument("--targets", default="", help="comma-separated subset of target ids")
    p = add("reverify", cmd_reverify, "re-execute all final seeds (all arms) with the oracle")
    p.add_argument("--runs", type=int, default=None)
    p.add_argument("--vms", default="", help="comma-separated VM indices (default: all)")
    p = add("seedgen", cmd_seedgen, "upstream SeedGen baseline: prepare | run | collect | print-cmd")
    p.add_argument("action", choices=["prepare", "run", "collect", "print-cmd"])
    p.add_argument("--hours", type=float, default=None)
    p.add_argument("--reps", default="")
    p.add_argument("--targets", default="", help="comma-separated subset of target ids (same as ifz run)")
    p = add("analyze", cmd_analyze, "omission judges + statistics + report")
    p.add_argument("--target-strata", type=Path, help="pre-registered JSON annotations for evidence reports")
    p.add_argument("--evidence-only", action="store_true", help="offline reviewed evidence tables")
    p.add_argument("--evidence-reviews", type=Path, help="apply reviewed JSON to archived evidence")
    p.add_argument("--skip-judge", action="store_true")
    p.add_argument("--audit", action="store_true", help="export a CSV sample for human audit")
    p.add_argument("--audit-score", default="", help="filled audit CSV -> judge/human agreement (kappa)")
    p = add("repair", cmd_repair, "repair experiment: select FT failures | run ftr/ftx")
    p.add_argument("action", choices=["select", "freeze", "run"])
    p.add_argument("--plan", type=Path, help="manually approved candidate list to freeze")
    p.add_argument("--evidence-reviews", type=Path, help="pre-repair reviewed evidence JSON")
    p.add_argument("--max", type=int, help="optional cap on the draft candidate list")
    p.add_argument("--include-partial", action="store_true")
    p.add_argument("--vms", default="")
    p.add_argument("--hours", type=float, default=None)
    add("status", cmd_status, "progress")
    p = add("probe-test", cmd_probe_test, "run a program with a target's probes and show the record")
    p.add_argument("--target", required=True)
    p.add_argument("--program", required=True)
    p.add_argument("--vm", type=int, default=0)
    p = add("facts-targets", cmd_facts_targets, "draft targets + gold constraints from the dev fact base")
    p.add_argument("--facts", nargs="+", required=True, help="e.g. data/facts/io_uring.yaml data/facts/file.yaml")
    p.add_argument("--states", default="", help="data/facts/states.yaml")
    p.add_argument("--kernel-src", default="", help="linux-6.1 tree (to resolve enclosing functions)")
    p.add_argument("--out", default="targets/targets.draft.yaml")
    p.add_argument("--gold-dir", default="targets/gold")
    p = add("dry-run", cmd_dry_run, "offline end-to-end smoke test")
    p.add_argument("--out", default="")
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())

"""Experiment scheduler for the own arms (ft, st) and the arm-independent re-verification.

Scheduling:
  * extraction for every (target, rep) runs in a thread pool (LLM only, no VM);
  * each VM has one worker thread bound to its arm; tasks are consumed in
    rep-major order (all targets of rep 0, then rep 1, ...), so a run that is
    stopped early still has complete repetitions for every arm;
  * results are written per task; re-running the command resumes.
"""

from __future__ import annotations

import random
import signal
import threading
import time
import traceback
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from .extractor import extraction_path, run_extraction
from .generator import load_syntax_doc, run_generation, task_id
from .oracle import build_record, judge, probe_script
from .symbolize import Symbolizer
from .run_compat import IncompatibleRunError, arm_completion_errors, write_config_snapshot
from .targets import filter_targets, load_targets
from .util import append_jsonl, ensure_dir, iso, read_json, write_json


class Stop:
    def __init__(self, deadline: float | None):
        self.deadline = deadline
        self.flag = threading.Event()

    def __call__(self) -> bool:
        return self.flag.is_set() or (self.deadline is not None and time.time() >= self.deadline)


def make_symbolizer(cfg):
    if cfg.kernel.vmlinux and Path(cfg.kernel.vmlinux).exists():
        return Symbolizer(cfg.kernel.vmlinux, cfg.kernel.addr2line, cfg.kernel.src)
    print("WARNING: kernel.vmlinux not found; target-line coverage cannot be checked")
    return None


def run_experiment(cfg, llm, pool, *, hours: float | None = None, only_targets: list[str] | None = None,
                   sym=None, stop: Stop | None = None) -> int:
    out = ensure_dir(cfg.out)
    targets = filter_targets(load_targets(cfg.experiment.targets), only_targets)
    arms = cfg.experiment.arms
    reps = cfg.experiment.reps
    sym = sym if sym is not None else make_symbolizer(cfg)
    syntax_doc = load_syntax_doc(cfg.syzkaller.dir)
    stop = stop or Stop(time.time() + hours * 3600 if hours else None)
    status_path = out / "status.jsonl"
    write_config_snapshot(out, cfg, targets, arms, reps)

    def _sigint(signum, frame):
        print("\n[ifz] stop requested: no new tasks will start; running tasks finish their budget")
        stop.flag.set()
    try:
        signal.signal(signal.SIGINT, _sigint)
    except ValueError:  # not in main thread (tests)
        pass

    # ---- extraction futures (rep-major order so that rep 0 is ready first)
    ex_pool = ThreadPoolExecutor(max_workers=max(1, cfg.experiment.extraction_parallel))
    ex_futs: dict[tuple[str, int], Future] = {}
    ex_log = out / "events" / "extraction.jsonl"
    for rep in range(reps):
        for t in targets:
            ex_futs[(t.id, rep)] = ex_pool.submit(_safe_extract, cfg, llm, t, rep, out, ex_log, stop)

    # ---- per-arm task queues
    queues: dict[str, list] = {}
    for arm in arms:
        q = []
        for rep in range(reps):
            ts = list(targets)
            random.Random(f"{arm}-{rep}").shuffle(ts)  # decorrelate target order from VM/time-of-day
            q += [(t, rep) for t in ts]
        queues[arm] = q
    locks = {arm: threading.Lock() for arm in arms}

    def next_task(arm):
        with locks[arm]:
            while queues[arm]:
                t, rep = queues[arm].pop(0)
                if not (out / "results" / f"{task_id(arm, t.id, rep)}.json").exists():
                    return t, rep
            return None

    def worker(arm, ex):
        first = True
        while not stop():
            nt = next_task(arm)
            if nt is None:
                return
            t, rep = nt
            extraction = ex_futs[(t.id, rep)].result()
            if extraction is None:
                append_jsonl(status_path, {"t": iso(), "ev": "skip_no_extraction", "arm": arm,
                                           "target": t.id, "rep": rep})
                continue
            if cfg.vm.restart_between_tasks and not first:
                ex.restart()
            first = False
            if not ex.alive() and not ex.restart():
                append_jsonl(status_path, {"t": iso(), "ev": "vm_dead", "vm": ex.name})
                with locks[arm]:
                    queues[arm].insert(0, (t, rep))
                time.sleep(60)
                continue
            append_jsonl(status_path, {"t": iso(), "ev": "start", "arm": arm, "target": t.id, "rep": rep,
                                       "vm": ex.name})
            try:
                r = run_generation(cfg, llm, t, rep, arm, extraction, ex, sym, out, syntax_doc)
                append_jsonl(status_path, {"t": iso(), "ev": "done", "task": r["task"], "vm": ex.name,
                                           "any_goal_ok": r["any_goal_ok"], "any_pc_hit": r["any_pc_hit"],
                                           "stop": r["stop_reason"], "tokens": r["budget"]["tokens"],
                                           "execs": r["n_executions"]})
                print(f"[{iso()}] {r['task']}: goal={r['any_goal_ok']} pc={r['any_pc_hit']} "
                      f"execs={r['n_executions']} tokens={r['budget']['tokens']} stop={r['stop_reason']}")
            except Exception:  # noqa: BLE001
                append_jsonl(status_path, {"t": iso(), "ev": "task_crash", "arm": arm, "target": t.id,
                                           "rep": rep, "tb": traceback.format_exc()[-4000:]})
                print(f"[{iso()}] task crashed: {arm} {t.id} rep{rep}\n{traceback.format_exc()[-1500:]}")

    threads = []
    for arm in arms:
        for ex in pool.by_arm[arm]:
            th = threading.Thread(target=worker, args=(arm, ex), name=f"{arm}-{ex.name}", daemon=True)
            th.start()
            threads.append(th)
    try:
        while any(th.is_alive() for th in threads):
            time.sleep(2)
    except KeyboardInterrupt:
        stop.flag.set()
        for th in threads:
            th.join()
    ex_pool.shutdown(wait=False, cancel_futures=True)
    errors = arm_completion_errors(out, targets, arms, reps)
    if errors:
        for e in errors:
            print(f"[ifz] incomplete: {e}")
        print(f"[ifz] experiment loop finished at {iso()} with {len(errors)} completion error(s)")
        return 1
    print(f"[ifz] experiment loop finished at {iso()}")
    return 0


def _safe_extract(cfg, llm, t, rep, out, log_path, stop):
    if stop() and not extraction_path(out, t.id, rep).exists():
        return None
    try:
        rec = run_extraction(cfg, llm, t, rep, out, log_path)
        print(f"[{iso()}] extraction {t.id} rep{rep}: st_valid={rec['st']['valid']} "
              f"tokens={rec['research']['tokens']}")
        return rec
    except IncompatibleRunError:
        raise
    except Exception:  # noqa: BLE001
        append_jsonl(log_path, {"target": t.id, "rep": rep, "ev": "extract_crash", "tb": traceback.format_exc()})
        print(f"extraction crashed for {t.id} rep{rep}:\n{traceback.format_exc()[-1500:]}")
        return None


# --------------------------------------------------------------------------- re-verification
def collect_final_seeds(cfg) -> list[dict]:
    """Final programs of all arms (own arms + imported seedgen results)."""
    out = cfg.out
    seeds = []
    for p in sorted((out / "results").glob("*.json")):
        r = read_json(p)
        seeds.append({"task": r["task"], "arm": r["arm"], "target": r["target"], "rep": r["rep"],
                      "program": r.get("final_program", "")})
    sg = out / "seedgen" / "results.json"
    if sg.exists():
        for r in read_json(sg):
            seeds.append({"task": r["task"], "arm": "seedgen", "target": r["target"], "rep": r["rep"],
                          "program": r.get("seed_syz", "")})
    return seeds


def reverify(cfg, executors: list, runs: int | None = None, sym=None) -> None:
    """Re-execute every final seed `runs` times on fresh VMs with the oracle probe (arm-blind)."""
    out = cfg.out
    targets = {t.id: t for t in load_targets(cfg.experiment.targets)}
    runs = runs or cfg.experiment.reverify_runs
    sym = sym if sym is not None else make_symbolizer(cfg)
    seeds = [s for s in collect_final_seeds(cfg) if s["target"] in targets]
    todo = [s for s in seeds if not (out / "reverify" / f"{s['task']}.json").exists()]
    random.Random(0).shuffle(todo)  # arm-blind order
    lock = threading.Lock()
    print(f"[ifz] reverify: {len(todo)} seeds x {runs} runs on {len(executors)} VMs")

    def work(ex):
        while True:
            with lock:
                if not todo:
                    return
                s = todo.pop()
            t = targets[s["target"]]
            rec = {"task": s["task"], "arm": s["arm"], "target": s["target"], "rep": s["rep"], "runs": []}
            if s["program"].strip():
                bt = probe_script(t)
                for i in range(runs):
                    if cfg.vm.restart_between_tasks:
                        ex.restart()
                    res = ex.execute(s["program"], bt)
                    if res.vm_error:
                        ex.restart()
                        res = ex.execute(s["program"], bt)
                    v = judge(t, res, sym)
                    if i == 0:
                        # Arm-independent record (goal probe always shown) for the post-hoc judges.
                        rec["record"] = build_record(t, s["program"], res, v, cfg.kernel.src, True)
                    rec["runs"].append({"vm": ex.name, **v.to_json(), "vm_error": res.vm_error[-300:],
                                        "parse_error": res.parse_error[:300],
                                        "kernel_warnings": res.kernel_warnings})
            n_goal = sum(r["goal_ok"] for r in rec["runs"])
            n_pc = sum(r["pc_hit"] for r in rec["runs"])
            rec["goal_ok_majority"] = n_goal * 2 > runs
            rec["pc_hit_majority"] = n_pc * 2 > runs
            rec["goal_ok_any"] = n_goal > 0
            write_json(out / "reverify" / f"{s['task']}.json", rec)
            print(f"[{iso()}] reverify {s['task']}: goal {n_goal}/{runs}, pc {n_pc}/{runs}")

    threads = [threading.Thread(target=work, args=(ex,), daemon=True) for ex in executors]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

"""Repair (counterfactual) experiment: is handoff loss a *cause* of failure?

Take free-text (FT) tasks whose final seed was invalid and whose handoff lacked
reference constraints. Re-run each under two paired conditions on the same VMs:

  ftr  FT handoff + the missing reference constraints appended (repaired)
  ftx  FT handoff unchanged (plain re-run; controls for "second chance" luck)

If ftr rescues clearly more tasks than ftx, restoring the lost constraints is
what helps. Everything else (model, tools, budget, verifier) is unchanged.
"""

from __future__ import annotations

import copy
import random
import threading
import time
import traceback

from .analysis.frozen_plan import read_frozen_manifest
from .generator import load_syntax_doc, run_generation, task_id
from .runner import make_symbolizer
from .targets import load_targets
from .util import append_jsonl, iso, read_json, write_json

REPAIR_ARMS = ("ftr", "ftx")
RESTORE_HEADER = "Additional constraints (also required):"


def build_repaired_text(ft_text: str, restored: list[dict]) -> str:
    lines = [ft_text.rstrip(), "", RESTORE_HEADER]
    lines += [f"- {r['text']}" for r in restored]
    return "\n".join(lines) + "\n"


def select(cfg, max_tasks: int | None = None, include_partial: bool = False, seed: int = 0) -> list[dict]:
    out = cfg.out
    picks = []
    for p in sorted((out / "analysis" / "omission").glob("*.json")):
        row = read_json(p)
        t, rep = row["target"], row["rep"]
        rv = out / "reverify" / f"ft__{t}__rep{rep}.json"
        if not rv.exists() or read_json(rv)["goal_ok_majority"]:
            continue  # only FT failures
        statuses = ("absent", "partial") if include_partial else ("absent",)
        missing_ids = [rid for rid, v in row["match"]["ft"].items() if v.get("status") in statuses]
        if not missing_ids:
            continue
        refs = {r["id"]: r for r in row["reference"]}
        st_rv = out / "reverify" / f"st__{t}__rep{rep}.json"
        st_ok = st_rv.exists() and read_json(st_rv)["goal_ok_majority"]
        picks.append({"target": t, "rep": rep, "st_valid": st_ok, "restored_ids": missing_ids,
                      "restored": [refs[i] for i in missing_ids]})
    rnd = random.Random(seed)
    rnd.shuffle(picks)
    # Prefer pairs where ST succeeded (the cases the paper explains), then the rest.
    picks.sort(key=lambda x: not x["st_valid"])
    picks = picks[:max_tasks]
    write_json(out / "repair" / "candidates.json", picks)
    print(f"drafted {len(picks)} candidates for review "
          f"({sum(p['st_valid'] for p in picks)} with ST success) -> {out / 'repair' / 'candidates.json'}")
    return picks


def run(cfg, llm, executors: list, hours: float | None = None, sym=None) -> None:
    out = cfg.out
    plan = read_frozen_manifest(out)["plan"]
    targets = {t.id: t for t in load_targets(cfg.experiment.targets)}
    sym = sym if sym is not None else make_symbolizer(cfg)
    syntax_doc = load_syntax_doc(cfg.syzkaller.dir)
    deadline = time.time() + hours * 3600 if hours else None
    tasks = []
    for item in plan:
        for arm in REPAIR_ARMS:
            if not (out / "results" / f"{task_id(arm, item['target'], item['rep'])}.json").exists():
                tasks.append((arm, item))
    random.Random(1).shuffle(tasks)  # interleave arms over VMs and time
    lock = threading.Lock()
    status = out / "status.jsonl"
    print(f"[ifz] repair: {len(tasks)} tasks on {len(executors)} VMs")

    def worker(ex):
        first = True
        while not (deadline and time.time() >= deadline):
            with lock:
                if not tasks:
                    return
                arm, item = tasks.pop()
            t = targets[item["target"]]
            ex_rec = read_json(out / "extraction" / f"{t.id}__rep{item['rep']}.json")
            ex_rec = copy.deepcopy(ex_rec)
            if arm == "ftr":
                ex_rec["ftr"] = {"text": build_repaired_text(ex_rec["ft"]["text"], item["restored"]),
                                 "tokens": ex_rec["ft"]["tokens"]}
            if cfg.vm.restart_between_tasks and not first:
                ex.restart()
            first = False
            append_jsonl(status, {"t": iso(), "ev": "start", "arm": arm, "target": t.id, "rep": item["rep"]})
            try:
                r = run_generation(cfg, llm, t, item["rep"], arm, ex_rec, ex, sym, out, syntax_doc)
                append_jsonl(status, {"t": iso(), "ev": "done", "task": r["task"], "any_goal_ok": r["any_goal_ok"]})
                print(f"[{iso()}] {r['task']}: goal={r['any_goal_ok']} execs={r['n_executions']}")
            except Exception:  # noqa: BLE001
                append_jsonl(status, {"t": iso(), "ev": "task_crash", "arm": arm, "target": t.id,
                                      "tb": traceback.format_exc()[-3000:]})

    threads = [threading.Thread(target=worker, args=(e,), daemon=True) for e in executors]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

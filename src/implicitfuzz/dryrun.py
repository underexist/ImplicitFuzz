"""Offline end-to-end smoke test: scripted LLM + fake VM + fake symbolizer.

Exercises extraction (both forks), generation, verification, the oracle, the
scheduler, re-verification, the omission judges, statistics and the report.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from .config import load_config
from .llm import FakeLLM
from .runner import Stop, reverify, run_experiment
from .vm import FakeExecutor, VMPool

TARGET_PC = 0xffffffff81000123

KERNEL_C = """\
// demo kernel file
#include <demo.h>

int demo_target(struct sock *sk, int flags)
{
\tif (sk->sk_state != TCP_LISTEN)
\t\treturn -EINVAL;
\tif (flags & 1)
\t\treturn -EAGAIN;
\tdo_the_thing(sk);
\treturn 0;
}
"""


class FakeSymbolizer:
    def symbolize(self, pcs):
        return {pc: ([("demo_target", "net/demo.c", 10)] if pc == TARGET_PC else [("other_fn", "net/other.c", 1)])
                for pc in pcs}


def _last_user(messages) -> str:
    for m in reversed(messages):
        if m["role"] == "user":
            return m["content"]
    return ""


def script(messages, tools):
    system = messages[0]["content"]
    user = _last_user(messages)
    n_tool = sum(1 for m in messages if m["role"] == "tool")
    if "meticulous evaluator" in system:
        if "List every distinct atomic" in user:
            return json.dumps({"constraints": [
                {"text": "socket must be in TCP_LISTEN", "has_value": True, "has_when": False, "has_how": True,
                 "has_evidence": False}]}), []
        if "Merge them" in user:
            return json.dumps({"reference": [
                {"id": "R1", "text": "sk_state == TCP_LISTEN (10) at demo_target", "category": "object_state",
                 "sources": ["A1", "B1"]},
                {"id": "R2", "text": "flags bit0 must be clear", "category": "value", "sources": ["A2"]}]}), []
        if "decide whether the handoff conveys" in user:
            import re
            ref_part, handoff = user.split("<<<", 1)
            ids = re.findall(r"^([RG]\d+) ", ref_part, flags=re.M)
            conveys_flags = '"C2"' in handoff or "flags" in handoff
            return json.dumps({"items": [{"id": i, "status": "full" if (i.endswith("1") or conveys_flags) else "absent",
                                          "missing": "", "quote": ""} for i in ids]}), []
        return json.dumps({"items": [{"id": "R1", "status": "satisfied", "evidence": "probe"},
                                     {"id": "R2", "status": "unknown", "evidence": ""}]}), []
    if "Constraint Extractor" in system and "You are the Constraint Extractor" in system:
        if "FORMAT: reply with ONE JSON" in user:
            return json.dumps({"target": "net/demo.c:10", "goal_restatement": "listen state", "entry_points": ["listen"],
                               "constraints": [
                                   {"id": "C1", "category": "object_state", "object": "struct sock", "field": "sk_state",
                                    "relation": "==", "value": "TCP_LISTEN (10)", "when": "entry of demo_target",
                                    "how_to_satisfy": "socket+bind+listen", "syscalls": ["listen"],
                                    "evidence": [{"file": "net/demo.c", "line": 6, "code": "if (sk->sk_state != TCP_LISTEN)"}],
                                    "depends_on": [], "confidence": "high"},
                                   {"id": "C2", "category": "value", "object": "flags argument", "field": "flags",
                                    "relation": "bit_clear", "value": "bit 0", "when": "call", "how_to_satisfy": "pass flags=0",
                                    "syscalls": [], "evidence": [], "depends_on": ["C1"], "confidence": "medium"}],
                               "suggested_sequence": ["C1", "C2"], "open_questions": []}), []
        if "natural-language note" in user:
            return "The socket must be listening (TCP_LISTEN) before demo_target runs; call listen() first.", []
        if n_tool == 0:
            return "", [("grep_kernel", {"pattern": "sk_state", "path": "net"})]
        return "", [("research_done", {})]
    if "You are the Seed Generator" in system:
        runs = sum(1 for m in messages if m["role"] == "tool" and "program_id:" in m.get("content", ""))
        if runs == 0 and n_tool == 0:
            return "", [("run_program", {"program": "BAD()\n", "intent": "syntax error on purpose"})]
        if runs == 0:
            return "", [("run_program", {"program": "r0 = socket$inet_tcp(0x2, 0x1, 0x0)\n", "intent": "make socket"})]
        if runs == 1:
            return "", [("run_program", {"program": "r0 = socket$inet_tcp(0x2, 0x1, 0x0)\nlisten(r0, 0x5) # backlog\n",
                                         "intent": "listen"})]
        return "", [("finish", {"program_id": f"P{runs}", "reason": "goal reached"})]
    if "You are the Verifier" in system:
        ok = "probe 'goal'" in user and "state=10" in user
        if "FORMAT: reply with ONE JSON" in system:
            return json.dumps({"goal_satisfied": ok, "constraints": [{"id": "C1", "status": "satisfied" if ok else "violated",
                                                                      "evidence": "probe"}],
                               "divergence": "" if ok else "not listening", "next_steps": ["call listen"]}), []
        return ("Goal satisfied." if ok else "The socket is not listening; call listen()."), []
    return "ok", []


def dry_run(d: Path) -> None:
    d.mkdir(parents=True, exist_ok=True)
    ks = d / "linux"
    (ks / "net").mkdir(parents=True, exist_ok=True)
    (ks / "Makefile").write_text("# fake\n")
    (ks / "net" / "demo.c").write_text(KERNEL_C)
    (ks / ".config").write_text("CONFIG_NET=y\nCONFIG_INET=y\n")
    syz = d / "syzkaller" / "sys" / "linux"
    syz.mkdir(parents=True, exist_ok=True)
    (syz / "socket.txt").write_text("listen(fd sock, backlog int32)\n")
    targets = {"targets": [{
        "id": "demo_listen", "file": "net/demo.c", "line": 10, "function": "demo_target",
        "goal": "When demo_target() runs, sk->sk_state must be TCP_LISTEN (10).",
        "probe": {"attach": "kprobe:demo_target", "record": {"state": "((struct sock *)arg0)->__sk_common.skc_state"},
                  "predicate": "state == 10"}}]}
    (d / "targets.yaml").write_text(yaml.safe_dump(targets))
    (d / "gold").mkdir(exist_ok=True)
    (d / "gold" / "demo_listen.yaml").write_text(yaml.safe_dump({"constraints": [
        {"text": "socket is listening (TCP_LISTEN)", "category": "object_state"},
        {"text": "flags bit 0 clear", "category": "value"}]}))
    conf = {
        "experiment": {"name": "dry", "out_dir": str(d / "run"), "targets": str(d / "targets.yaml"), "reps": 2,
                       "reverify_runs": 3},
        "kernel": {"src": str(ks), "config": str(ks / ".config")},
        "syzkaller": {"dir": str(d / "syzkaller")},
        "budget": {"tokens_per_task": 200000, "executions_per_task": 5},
        "vm": {"restart_between_tasks": False},
    }
    (d / "config.yaml").write_text(yaml.safe_dump(conf))
    cfg = load_config(str(d / "config.yaml"))
    llm = FakeLLM(script)
    pool = VMPool({"ft": [FakeExecutor("fake0", TARGET_PC)], "st": [FakeExecutor("fake1", TARGET_PC)]})
    sym = FakeSymbolizer()
    run_experiment(cfg, llm, pool, sym=sym, stop=Stop(None))
    results = list((cfg.out / "results").glob("*.json"))
    assert len(results) == 4, f"expected 4 task results, got {len(results)}"
    for p in results:
        r = json.loads(p.read_text())
        assert r["any_goal_ok"], f"{p.name}: goal not reached in dry run"
        assert r["final_program_id"] == "P2", r["final_program_id"]
        assert r["n_parse_errors"] == 1
    # fake seedgen result to exercise the external arm path
    sg = cfg.out / "seedgen"
    sg.mkdir(parents=True, exist_ok=True)
    (sg / "results.json").write_text(json.dumps([
        {"task": f"seedgen__demo_listen__rep{r}", "arm": "seedgen", "target": "demo_listen", "rep": r,
         "seed_syz": "r0 = socket$inet_tcp(0x2, 0x1, 0x0)\nlisten(r0, 0x5)\n", "pc_success": True, "give_up": False,
         "reason": "", "error": "", "duration_s": 100, "tokens": 5000,
         "analyzer_handoffs": ["Call listen() on a TCP socket."]} for r in range(2)]))
    reverify(cfg, [FakeExecutor("fakeR", TARGET_PC)], sym=sym)
    from .analysis.judges import run_omission_analysis
    from .analysis.report import write_report
    from .analysis.stats import summarize
    run_omission_analysis(cfg, llm)
    s = summarize(cfg)
    write_report(cfg, s)
    assert s["arms"]["st"]["valid_seed_rate"] == 1.0
    assert s["arms"]["seedgen"]["pc_valid_rate"] == 1.0
    assert s["arms"]["seedgen"]["valid_seed_rate"] == 0.0  # no 'backlog' marker -> state probe says 7
    assert s["omission"]["gold"]["n_target_reps"] == 2
    assert "length" in s["omission"]

    # ---- repair experiment: pretend the FT seeds failed re-verification
    from .analysis.judges import export_audit_csv, score_audit
    from . import repair
    for p in (cfg.out / "reverify").glob("ft__*.json"):
        rv = json.loads(p.read_text())
        rv["goal_ok_majority"] = False
        p.write_text(json.dumps(rv))
    plan = repair.select(cfg, max_tasks=5)
    assert plan and all(it["restored_ids"] == ["R2"] for it in plan)
    # Build a synthetic audit packet for the prospective-freeze path.
    from hashlib import sha256
    from .analysis.evidence import fingerprint
    from .analysis.frozen_plan import freeze_plan
    from .util import read_json, write_json
    votes, constraints = [], []
    for item in plan:
        key = {"target": item["target"], "rep": item["rep"]}
        stem = f"{item['target']}__rep{item['rep']}.json"
        rv_path = cfg.out / "reverify" / ("ft__" + stem)
        rv = read_json(rv_path)
        ex_path = cfg.out / "extraction" / stem
        ex = read_json(ex_path)
        text = item["restored"][0]["text"]
        ex["transcript"].append({"role": "assistant", "content": text})
        write_json(ex_path, ex)
        constraints.append(dict(key, constraint=text, correct=True, kind="necessary", kind_basis="fixture",
                                source="documented", message=len(ex["transcript"]) - 1, quote=text,
                                ft="absent", st="full", input_hash=fingerprint({k: ex[k] for k in ("transcript", "ft", "st")})))
        for i, run in enumerate(rv["runs"]):
            run.update(pc_hit=False, state_ok=False, goal_ok=False)
            raw = f"dry-run fixture {stem}, run {i}: all calls missed".encode()
            trace = cfg.out / f"mock-{stem}-{i}.txt"
            trace.write_bytes(raw)
            ref = dict(file=trace.name, line=1, quote="all calls missed", sha256=sha256(raw).hexdigest())
            votes.append(dict(key, arm="ft", index=i, run_hash=fingerprint(run), label="miss",
                              evidence=trace.name, all_candidates_excluded=True, exclusion_ref=ref))
        write_json(rv_path, rv)
    review_path = cfg.out / "mock-review.json"
    write_json(review_path, dict(replays=votes, constraints=constraints))
    freeze_plan(cfg.out, cfg.out / "repair/candidates.json", review_path)
    repair.run(cfg, llm, [FakeExecutor("fakeA", TARGET_PC), FakeExecutor("fakeB", TARGET_PC)], sym=sym)
    assert (cfg.out / "results" / "ftr__demo_listen__rep0.json").exists()
    prompt = json.loads((cfg.out / "transcripts" / "ftr__demo_listen__rep0.json").read_text())[1]["content"]
    assert "Additional constraints (also required):" in prompt and "flags bit0" in prompt
    reverify(cfg, [FakeExecutor("fakeR", TARGET_PC)], sym=sym)
    s = summarize(cfg)
    assert s["repair"]["completed_pairs"] == len(plan), s["repair"]
    csv_path = export_audit_csv(cfg, n_per_arm=3)
    import csv
    rows = list(csv.DictReader(open(csv_path)))
    for r in rows:
        r["human"] = r["judge"]
    with open(csv_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    s["audit"] = score_audit(str(csv_path))
    assert s["audit"]["agreement_3way"] == 1.0
    write_report(cfg, s)

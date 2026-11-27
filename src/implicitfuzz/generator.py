"""One generation episode: Generator <-> (VM + Verifier) loop for a single (arm, target, rep)."""

from __future__ import annotations

import time
from pathlib import Path

from . import prompts
from .agent import Agent, Tool, ToolError, obj_schema
from .budget import Budget
from .extractor import handoff_for_arm
from .oracle import build_record, judge, probe_script
from .tools import function_source, make_research_tools
from .run_compat import record_evaluable
from .util import append_jsonl, write_json
from .verifier import run_verifier


def clean_program(text: str) -> str:
    s = text.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[1] if "\n" in s else ""
        if s.rstrip().endswith("```"):
            s = s.rstrip()[:-3]
    return s.strip() + "\n"


def task_id(arm: str, target_id: str, rep: int) -> str:
    return f"{arm}__{target_id}__rep{rep}"


def load_syntax_doc(syz_dir: str) -> str:
    p = Path(syz_dir or "") / "docs" / "program_syntax.md"
    if syz_dir and p.exists():
        return "\nsyzkaller program syntax reference:\n" + p.read_text(errors="replace")[:20000]
    return ""


def run_generation(cfg, llm, target, rep: int, arm: str, extraction: dict, executor, sym,
                   out: Path, syntax_doc: str = "") -> dict:
    b = cfg.budget
    tid = task_id(arm, target.id, rep)
    events_path = out / "events" / f"{tid}.jsonl"
    log = lambda rec: append_jsonl(events_path, {"t": round(time.time(), 2), **rec})  # noqa: E731

    fmt, handoff, fork_tokens = handoff_for_arm(extraction, arm)
    budget = Budget(max_tokens=b.tokens_per_task, max_executions=b.executions_per_task,
                    max_parse_errors=b.parse_errors_per_task, max_wall_seconds=b.wall_seconds_per_task,
                    precharged_wall=extraction["research"]["wall"])
    budget.charge_tokens("extractor", extraction["research"]["tokens"])
    budget.charge_tokens("handoff", fork_tokens)
    bt = probe_script(target)
    programs: dict[str, str] = {}
    executions: list[dict] = []
    t_start = time.time()

    def run_program(a):
        if not budget.can_execute():
            raise ToolError("execution budget exhausted; call finish now")
        prog = clean_program(a["program"])
        res = executor.execute(prog, bt)
        if res.vm_error:
            log({"ev": "vm_error", "vm": executor.name, "error": res.vm_error[-500:]})
            executor.restart()
            res = executor.execute(prog, bt)
            if res.vm_error:
                executor.restart()
                budget.executions += 1
                return f"VM failure while executing (not your fault, but counted): {res.vm_error[-300:]}"
        if res.parse_error:
            budget.parse_errors += 1
            log({"ev": "parse_error", "error": res.parse_error[:500]})
            return res.call_summary() + "\nFix the program text and call run_program again."
        budget.executions += 1
        pid = f"P{budget.executions}"
        programs[pid] = prog
        v = judge(target, res, sym)
        record = build_record(target, prog, res, v, cfg.kernel.src, cfg.experiment.expose_goal_probe_to_verifier)
        ver = run_verifier(llm, arm, budget, goal=target.goal, target=target, handoff_fmt=fmt, handoff=handoff,
                           program_id=pid, program=prog, record=record, max_tokens=b.handoff_max_tokens)
        ex = {"id": pid, "t": round(time.time() - t_start + budget.precharged_wall, 1),
              "tokens": budget.tokens, "intent": a.get("intent", ""), "oracle": v.to_json(),
              "verifier_goal_satisfied": (ver["json"] or {}).get("goal_satisfied") if ver["json"] else None,
              "verifier_constraints": (ver["json"] or {}).get("constraints") if ver["json"] else None,
              "verifier_error": ver["error"], "kernel_warnings": res.kernel_warnings,
              "exec": res.to_json()}
        executions.append(ex)
        log({"ev": "execution", **{k: ex[k] for k in ("id", "t", "tokens", "oracle", "verifier_goal_satisfied")}})
        append_jsonl(out / "programs" / f"{tid}.jsonl", {"id": pid, "program": prog, "record": record,
                                                         "verifier": ver["text"]})
        covered = "YES" if v.pc_hit else "NO"
        return (f"program_id: {pid}\n[Per-call results]\n{res.call_summary()}\n"
                f"Target line covered: {covered}\n\n=== VERIFIER REPORT ===\n{ver['text']}\n=== END ===\n"
                f"Budget used: {budget.executions}/{b.executions_per_task} executions, "
                f"{budget.tokens}/{b.tokens_per_task} tokens.")

    def finish(a):
        if a.get("give_up"):
            return {"give_up": True, "reason": a.get("reason", "")}
        pid = a.get("program_id", "")
        if pid not in programs:
            raise ToolError(f"unknown program_id '{pid}'; executed programs: {', '.join(programs) or 'none'}")
        return {"give_up": False, "program_id": pid, "reason": a.get("reason", "")}

    tools = make_research_tools(cfg.kernel.src, cfg.kernel.config, cfg.syzkaller.dir)
    tools += [
        Tool("run_program", "Execute a syzkaller program on the VM and get call results plus the Verifier report.",
             obj_schema({"program": {"type": "string", "description": "syzlang program text"},
                         "intent": {"type": "string", "description": "what this attempt tries to establish"}},
                        ["program"]), run_program),
        Tool("finish", "Submit your best executed program (program_id) or give up.",
             obj_schema({"program_id": {"type": "string"}, "give_up": {"type": "boolean"},
                         "reason": {"type": "string"}}), finish, terminal=True),
    ]
    fn_src, fn_start, _ = function_source(cfg.kernel.src, target.file, target.line)
    agent = Agent(llm, "generator", prompts.GENERATOR_SYSTEM.format(syntax_doc=syntax_doc), tools, budget,
                  max_iterations=b.generator_max_iterations, tool_output_max_chars=b.tool_output_max_chars,
                  context_soft_limit=b.context_soft_limit_tokens, log=log)
    res = agent.run(prompts.GENERATOR_TASK.format(
        file=target.file, line=target.line, function=target.function, goal=target.goal, fn_start=fn_start,
        fn_source=fn_src, fmt=fmt, handoff=handoff, max_exec=b.executions_per_task, max_tokens=b.tokens_per_task))

    final_id, give_up, fallback, reason = "", False, False, ""
    if res.final_tool == "finish" and isinstance(res.final_value, dict):
        give_up = res.final_value["give_up"]
        final_id = res.final_value.get("program_id", "")
        reason = res.final_value.get("reason", "")
    if not final_id and not give_up and executions:
        # Budget ran out without a submission: take the last executed program.
        final_id, fallback = executions[-1]["id"], True
    first = next((e for e in executions if e["oracle"]["goal_ok"]), None)
    first_pc = next((e for e in executions if e["oracle"]["pc_hit"]), None)
    final_ex = next((e for e in executions if e["id"] == final_id), None)
    result = {
        "task": tid, "arm": arm, "target": target.id, "rep": rep, "vm": executor.name,
        "llm_model": cfg.llm.model,
        "stop_reason": res.stop_reason, "iterations": res.iterations,
        "final_program_id": final_id, "final_program": programs.get(final_id, ""), "give_up": give_up,
        "fallback_final": fallback, "reason": reason,
        "final_online": final_ex["oracle"] if final_ex else None,
        "any_goal_ok": first is not None, "any_pc_hit": first_pc is not None,
        "first_goal": {k: first[k] for k in ("id", "t", "tokens")} if first else None,
        "first_pc": {k: first_pc[k] for k in ("id", "t", "tokens")} if first_pc else None,
        "n_executions": budget.executions, "n_parse_errors": budget.parse_errors,
        "budget": budget.snapshot(), "handoff_format": fmt,
        "executions": [{k: e[k] for k in ("id", "t", "tokens", "oracle", "verifier_goal_satisfied",
                                          "verifier_constraints", "kernel_warnings")} for e in executions],
    }
    result["evaluable"] = record_evaluable(result)
    if not result["evaluable"]:
        result["infra_fault"] = "guest produced no executed call records"
    write_json(out / "transcripts" / f"{tid}.json", res.messages)
    write_json(out / "results" / f"{tid}.json", result)
    return result

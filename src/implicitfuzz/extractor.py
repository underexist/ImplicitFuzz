"""Constraint Extractor with a forked handoff.

One research conversation per (target, rep); it is then forked twice at the
handoff step: once asked for structured JSON (ST), once for free text (FT).
Both arms therefore start from the same knowledge, and differ only in the
handoff format. The research tokens are charged to both arms.
"""

from __future__ import annotations

import copy
import time
from pathlib import Path

from . import prompts
from .agent import Agent, Tool, obj_schema
from .budget import Budget
from .constraints import SchemaError, render_structured, validate_handoff
from .targets import Target
from .tools import function_source, make_research_tools
from .run_compat import configured_model, refuse_model_mismatch
from .util import append_jsonl, extract_json_block, read_json, write_json


def extraction_path(out: Path, target_id: str, rep: int) -> Path:
    return out / "extraction" / f"{target_id}__rep{rep}.json"


def run_extraction(cfg, llm, target: Target, rep: int, out: Path, log_path: Path | None = None) -> dict:
    path = extraction_path(out, target.id, rep)
    if path.exists():
        rec = read_json(path)
        refuse_model_mismatch(configured_model(cfg), rec.get("llm_model"), f"extraction {path}")
        return rec
    b = cfg.budget
    # The extractor has its own cap (half the task budget) so a runaway search cannot starve generation.
    budget = Budget(max_tokens=b.tokens_per_task // 2, max_executions=0, max_parse_errors=0,
                    max_wall_seconds=b.wall_seconds_per_task / 2)
    log = (lambda rec: append_jsonl(log_path, {"target": target.id, "rep": rep, **rec})) if log_path else None
    tools = make_research_tools(cfg.kernel.src, cfg.kernel.config, cfg.syzkaller.dir)
    tools.append(Tool("research_done", "Call when research is complete (no arguments).",
                      obj_schema({}), lambda a: "ok", terminal=True))
    agent = Agent(llm, "extractor", prompts.EXTRACTOR_SYSTEM, tools, budget,
                  max_iterations=b.extractor_max_iterations, tool_output_max_chars=b.tool_output_max_chars,
                  context_soft_limit=b.context_soft_limit_tokens, log=log)
    fn_src, fn_start, _ = function_source(cfg.kernel.src, target.file, target.line)
    t0 = time.time()
    res = agent.run(prompts.EXTRACTOR_TASK.format(
        file=target.file, line=target.line, function=target.function, goal=target.goal,
        fn_start=fn_start, fn_source=fn_src))
    research_tokens = budget.tokens
    research_wall = time.time() - t0
    schemas = [t.schema() for t in tools]

    # ---- ST fork
    st_msgs = copy.deepcopy(res.messages)
    _close_dangling(st_msgs)
    st_msgs.append({"role": "user", "content": prompts.HANDOFF_ST})
    st_tokens, st_handoff, st_raw, st_err, st_warn = 0, None, "", "", []
    for attempt in range(3):
        r = _chat_final(llm, st_msgs, schemas, b.handoff_max_tokens)
        st_tokens += r.total_tokens
        st_raw = r.content
        st_msgs.append(r.raw_message)
        try:
            st_handoff, st_warn = validate_handoff(extract_json_block(r.content))
            st_err = ""
            break
        except (SchemaError, ValueError) as e:
            st_err = str(e)
            if r.tool_calls:
                for tc in r.tool_calls:
                    st_msgs.append({"role": "tool", "tool_call_id": tc["id"], "name": tc["name"],
                                    "content": "tools are disabled now"})
            st_msgs.append({"role": "user", "content": prompts.HANDOFF_ST_RETRY.format(error=e)})

    # ---- FT fork
    ft_msgs = copy.deepcopy(res.messages)
    _close_dangling(ft_msgs)
    ft_msgs.append({"role": "user", "content": prompts.HANDOFF_FT})
    ft_tokens, ft_text = 0, ""
    for attempt in range(2):
        r = _chat_final(llm, ft_msgs, schemas, b.handoff_max_tokens)
        ft_tokens += r.total_tokens
        ft_text = r.content.strip()
        if ft_text:
            break
        ft_msgs.append(r.raw_message)
        for tc in r.tool_calls:
            ft_msgs.append({"role": "tool", "tool_call_id": tc["id"], "name": tc["name"],
                            "content": "tools are disabled now"})
        ft_msgs.append({"role": "user", "content": "Write the handoff note now as plain text."})

    rec = {
        "target": target.id, "rep": rep, "llm_model": configured_model(cfg),
        "research": {"tokens": research_tokens, "wall": round(research_wall, 1),
                     "iterations": res.iterations, "stop_reason": res.stop_reason,
                     "tokens_by_role": dict(budget.tokens_by_role)},
        "st": {"handoff": st_handoff, "text": render_structured(st_handoff) if st_handoff else st_raw,
               "valid": st_handoff is not None, "error": st_err, "warnings": st_warn, "tokens": st_tokens},
        "ft": {"text": ft_text, "tokens": ft_tokens},
        "transcript": res.messages,
    }
    write_json(path, rec)
    return rec


def _chat_final(llm, messages, schemas, max_tokens):
    """Ask for a plain-text answer at the end of a tool conversation.

    Prefer tool_choice='none' (tools stay declared because the history contains tool calls); fall back
    to no tool_choice if the provider rejects it."""
    try:
        return llm.chat(messages, schemas, max_tokens=max_tokens, tool_choice="none")
    except Exception as e:  # noqa: BLE001
        if "400" not in str(e):
            raise
        return llm.chat(messages, schemas, max_tokens=max_tokens)


def _close_dangling(messages: list[dict]) -> None:
    """Make sure every assistant tool_call has a tool reply (agent may stop mid-turn on budget)."""
    answered = {m.get("tool_call_id") for m in messages if m.get("role") == "tool"}
    fixed = []
    for m in messages:
        fixed.append(m)
        for tc in m.get("tool_calls") or []:
            if tc["id"] not in answered:
                fixed.append({"role": "tool", "tool_call_id": tc["id"], "name": tc["function"]["name"],
                              "content": "not executed"})
    messages[:] = fixed


def handoff_for_arm(ex: dict, arm: str) -> tuple[str, str, int]:
    """Return (format label, handoff text, handoff-fork tokens) for the arm."""
    if arm == "st":
        return "structured JSON", ex["st"]["text"], ex["st"]["tokens"]
    if arm == "ftr":  # repair experiment: FT note + restored constraints
        return "free text", ex["ftr"]["text"], ex["ftr"]["tokens"]
    return "free text", ex["ft"]["text"], ex["ft"]["tokens"]  # ft, ftx

"""Verifier agent: interprets one execution record against the handoff (format follows the arm)."""

from __future__ import annotations

import json

from . import prompts
from .budget import Budget
from .util import extract_json_block


def run_verifier(llm, arm: str, budget: Budget, *, goal: str, target, handoff_fmt: str, handoff: str,
                 program_id: str, program: str, record: str, max_tokens: int) -> dict:
    system = prompts.VERIFIER_SYSTEM_ST if arm == "st" else prompts.VERIFIER_SYSTEM_FT
    user = prompts.VERIFIER_TASK.format(goal=goal, file=target.file, line=target.line, function=target.function,
                                        fmt=handoff_fmt, handoff=handoff, program_id=program_id,
                                        program=program, record=record)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    out = {"text": "", "json": None, "error": ""}
    for attempt in range(2 if arm == "st" else 1):
        try:
            r = llm.chat(messages, None, max_tokens=max_tokens)
        except Exception as e:  # noqa: BLE001
            out["error"] = str(e)
            out["text"] = "(verifier unavailable for this execution)"
            return out
        budget.charge_tokens("verifier", r.total_tokens)
        out["text"] = r.content.strip()
        if arm != "st":
            return out
        try:
            obj = extract_json_block(r.content)
            if not isinstance(obj, dict) or "goal_satisfied" not in obj:
                raise ValueError("missing 'goal_satisfied'")
            out["json"] = obj
            out["text"] = json.dumps(obj, indent=1, ensure_ascii=False)
            return out
        except ValueError as e:
            out["error"] = str(e)
            messages += [r.raw_message, {"role": "user", "content":
                         f"Invalid: {e}. Reply with ONE JSON object in the required format only."}]
    return out

"""Generic tool-calling agent loop shared by extractor, generator and verifier."""

from __future__ import annotations

import json
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

from .budget import Budget
from .util import truncate


class ToolError(Exception):
    """Raised by a tool to return an error message to the model."""


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict                     # JSON schema (type=object)
    fn: Callable[[dict], Any]
    terminal: bool = False               # calling it ends the agent run (if fn doesn't raise)

    def schema(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters}}


def obj_schema(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


@dataclass
class AgentResult:
    messages: list[dict]
    final_tool: str = ""                 # name of terminal tool called ("" if none)
    final_args: dict = field(default_factory=dict)
    final_value: Any = None              # return value of terminal tool fn
    final_text: str = ""
    stop_reason: str = ""                # terminal | text | max_iterations | budget:<why> | error
    iterations: int = 0


class Agent:
    def __init__(self, llm, role: str, system: str, tools: list[Tool], budget: Budget, *,
                 max_iterations: int = 60, tool_output_max_chars: int = 12000,
                 context_soft_limit: int = 250_000, require_terminal: bool = True,
                 max_tokens_per_call: int | None = None, log: Callable[[dict], None] | None = None,
                 budget_grace_calls: int = 1):
        self.llm = llm
        self.role = role
        self.system = system
        self.tools = {t.name: t for t in tools}
        self.budget = budget
        self.max_iterations = max_iterations
        self.tool_output_max_chars = tool_output_max_chars
        self.context_soft_limit = context_soft_limit
        self.require_terminal = require_terminal
        self.max_tokens_per_call = max_tokens_per_call
        self.log = log or (lambda rec: None)
        self.budget_grace_calls = budget_grace_calls

    # ------------------------------------------------------------------
    def run(self, user_prompt: str | None = None, messages: list[dict] | None = None) -> AgentResult:
        if messages is None:
            messages = [{"role": "system", "content": self.system}]
        if user_prompt:
            messages.append({"role": "user", "content": user_prompt})
        res = AgentResult(messages=messages)
        nudges = 0
        grace = self.budget_grace_calls
        last_prompt_tokens = 0
        schemas = [t.schema() for t in self.tools.values()]
        terminal_names = [n for n, t in self.tools.items() if t.terminal]
        for it in range(self.max_iterations):
            res.iterations = it + 1
            why = self.budget.exhausted()
            if why:
                if grace <= 0 or not terminal_names:
                    res.stop_reason = f"budget:{why}"
                    return res
                grace -= 1
                messages.append({"role": "user", "content": (
                    f"BUDGET EXHAUSTED ({why}). You get exactly one more turn: call "
                    f"{' or '.join(terminal_names)} now with your best current answer.")})
            if last_prompt_tokens > self.context_soft_limit:
                self._elide(messages)
            try:
                resp = self.llm.chat(messages, schemas or None, max_tokens=self.max_tokens_per_call)
            except Exception as e:  # noqa: BLE001 - logged and surfaced as stop reason
                self.log({"ev": "llm_error", "role": self.role, "error": str(e)})
                res.stop_reason = "error"
                res.final_text = str(e)
                return res
            last_prompt_tokens = resp.prompt_tokens
            self.budget.charge_tokens(self.role, resp.total_tokens)
            self.log({"ev": "llm", "role": self.role, "it": it, "prompt_tokens": resp.prompt_tokens,
                      "completion_tokens": resp.completion_tokens, "latency": round(resp.latency, 2),
                      "n_tool_calls": len(resp.tool_calls), "finish": resp.finish_reason})
            messages.append(resp.raw_message)
            if not resp.tool_calls:
                res.final_text = resp.content
                if not self.require_terminal or not terminal_names:
                    res.stop_reason = "text"
                    return res
                nudges += 1
                if nudges > 3:
                    res.stop_reason = "text"
                    return res
                messages.append({"role": "user", "content": (
                    f"Continue. Use the tools; when you are done you MUST call {' or '.join(terminal_names)}.")})
                continue
            for call in resp.tool_calls:
                out, terminal_value, ok = self._invoke(call)
                messages.append({"role": "tool", "tool_call_id": call["id"], "name": call["name"],
                                 "content": out})
                if ok and call["name"] in terminal_names:
                    res.final_tool = call["name"]
                    res.final_args = call["arguments"]
                    res.final_value = terminal_value
                    res.stop_reason = "terminal"
                    # Answer the remaining tool calls of this turn so the transcript stays valid.
                    for rest in resp.tool_calls[resp.tool_calls.index(call) + 1:]:
                        messages.append({"role": "tool", "tool_call_id": rest["id"], "name": rest["name"],
                                         "content": "ignored: agent already finished"})
                    return res
        res.stop_reason = "max_iterations"
        return res

    # ------------------------------------------------------------------
    def _invoke(self, call: dict) -> tuple[str, Any, bool]:
        name, args = call["name"], call["arguments"]
        tool = self.tools.get(name)
        if tool is None:
            return f"error: unknown tool '{name}'. Available: {', '.join(self.tools)}", None, False
        if "__invalid_json__" in args:
            return "error: tool arguments were not valid JSON", None, False
        missing = [k for k in tool.parameters.get("required", []) if k not in args]
        if missing:
            return f"error: missing required argument(s): {', '.join(missing)}", None, False
        try:
            value = tool.fn(args)
            ok = True
        except ToolError as e:
            value, ok = f"error: {e}", False
        except Exception as e:  # noqa: BLE001
            value, ok = f"error: tool crashed: {type(e).__name__}: {e}", False
            self.log({"ev": "tool_crash", "role": self.role, "tool": name, "tb": traceback.format_exc()[-3000:]})
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        self.log({"ev": "tool", "role": self.role, "tool": name, "ok": ok,
                  "args": {k: (v if len(str(v)) < 4000 else str(v)[:4000] + "...") for k, v in args.items()},
                  "out_chars": len(text)})
        return truncate(text, self.tool_output_max_chars), value, ok

    @staticmethod
    def _elide(messages: list[dict], keep_last: int = 8) -> None:
        tool_idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        for i in tool_idx[:-keep_last]:
            c = messages[i].get("content", "")
            if not c.startswith("[elided"):
                messages[i]["content"] = f"[elided to save context; was {len(c)} chars]"

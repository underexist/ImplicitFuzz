"""Per-task resource accounting. One Budget instance per (arm, target, rep) task."""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass, field


@dataclass
class Budget:
    max_tokens: int
    max_executions: int
    max_parse_errors: int
    max_wall_seconds: float
    started: float = field(default_factory=time.time)
    tokens: int = 0
    tokens_by_role: dict = field(default_factory=lambda: defaultdict(int))
    llm_calls_by_role: dict = field(default_factory=lambda: defaultdict(int))
    executions: int = 0
    parse_errors: int = 0
    precharged_wall: float = 0.0     # e.g. shared extraction wall time

    def charge_tokens(self, role: str, n: int) -> None:
        self.tokens += n
        self.tokens_by_role[role] += n
        self.llm_calls_by_role[role] += 1

    def elapsed(self) -> float:
        return time.time() - self.started + self.precharged_wall

    def exhausted(self) -> str:
        """Return a reason string if any hard limit is hit, else ''."""
        if self.tokens >= self.max_tokens:
            return "tokens"
        if self.elapsed() >= self.max_wall_seconds:
            return "wall"
        # A zero cap means "this meter is unused" (e.g. the extractor disables
        # program execution). Only treat executions/parse_errors as exhausted
        # when the cap is positive; otherwise 0 >= 0 would stop the research loop.
        if self.max_executions > 0 and self.executions >= self.max_executions:
            return "executions"
        if self.max_parse_errors > 0 and self.parse_errors >= self.max_parse_errors:
            return "parse_errors"
        return ""

    def can_execute(self) -> bool:
        return self.executions < self.max_executions and self.parse_errors < self.max_parse_errors

    def snapshot(self) -> dict:
        return {
            "tokens": self.tokens,
            "tokens_by_role": dict(self.tokens_by_role),
            "llm_calls_by_role": dict(self.llm_calls_by_role),
            "executions": self.executions,
            "parse_errors": self.parse_errors,
            "elapsed": round(self.elapsed(), 1),
            "limits": {"tokens": self.max_tokens, "executions": self.max_executions,
                       "parse_errors": self.max_parse_errors, "wall": self.max_wall_seconds},
        }

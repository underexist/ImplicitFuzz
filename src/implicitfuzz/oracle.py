"""Arm-independent ground truth (oracle) and the execution record shown to agents."""

from __future__ import annotations

from dataclasses import dataclass, field

from .probes import build_script, evaluate, parse_output
from .symbolize import Symbolizer, annotated_function, coverage_facts
from .targets import Target
from .vm import ExecResult, count_program_calls


@dataclass
class Verdict:
    executed: bool
    pc_hit: bool
    state_ok: bool | None          # None: target has no probe
    goal_ok: bool                  # the "valid seed" criterion
    probe_hits: int = 0
    probe_error: str = ""
    facts: dict = field(default_factory=dict)
    events: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {"executed": self.executed, "pc_hit": self.pc_hit, "state_ok": self.state_ok,
                "goal_ok": self.goal_ok, "probe_hits": self.probe_hits, "probe_error": self.probe_error,
                "target_hit_calls": self.facts.get("target_hit_calls", []),
                "n_pcs": self.facts.get("n_pcs", 0), "events": {k: v[:20] for k, v in self.events.items()}}


def probes_for(target: Target) -> list:
    return ([target.probe] if target.probe else []) + list(target.observe)


def probe_script(target: Target) -> str:
    return build_script(probes_for(target))


def judge(target: Target, res: ExecResult, sym: Symbolizer | None) -> Verdict:
    if not res.ok:
        return Verdict(executed=False, pc_hit=False, state_ok=None if not target.probe else False,
                       goal_ok=False, probe_error=res.probe_error)
    facts = coverage_facts(target, res.cover, sym)
    events = parse_output(res.probe_text, probes_for(target)) if probes_for(target) else {}
    state_ok = None
    hits = 0
    if target.probe:
        ev = evaluate(target.probe, events.get(target.probe.name, []))
        state_ok, hits = ev["satisfied"], ev["hits"]
    pc_hit = facts["target_hit"]
    if target.probe:
        goal = state_ok and (pc_hit or not target.require_pc)
    else:
        goal = pc_hit
    return Verdict(executed=True, pc_hit=pc_hit, state_ok=state_ok, goal_ok=bool(goal), probe_hits=hits,
                   probe_error=res.probe_error, facts=facts, events=events)


def build_record(target: Target, program: str, res: ExecResult, v: Verdict, kernel_src: str,
                 expose_goal_probe: bool) -> str:
    """Execution record given to the Verifier (identical construction for both arms)."""
    parts = ["[Per-call results]", res.call_summary(count_program_calls(program))]
    if not res.ok:
        if res.vm_error:
            parts.append(f"[VM error] {res.vm_error[-800:]}")
        return "\n".join(parts)
    f = v.facts
    parts.append("\n[Target coverage]")
    if not f.get("symbolized"):
        parts.append("(coverage symbolization unavailable)")
    else:
        hit = "YES" if v.pc_hit else "NO"
        calls = f.get("target_hit_calls") or []
        parts.append(f"Target line {target.file}:{target.line} covered: {hit}"
                     + (f" (by call(s) {', '.join(calls)})" if calls else ""))
        parts.append(annotated_function(kernel_src, target, f.get("fn_lines", [])))
        if f.get("file_functions"):
            parts.append("Functions in " + target.file + " that were hit (KCOV PC count): " +
                         ", ".join(f"{k}({n})" for k, n in f["file_functions"].items()))
        if f.get("path_functions"):
            parts.append("Path functions hit: " + ", ".join(
                f"{k}={'yes' if ok else 'no'}" for k, ok in f["path_functions"].items()))
    probes = ([target.probe] if (target.probe and expose_goal_probe) else []) + list(target.observe)
    if probes:
        parts.append("\n[Runtime probes (bpftrace) — raw values recorded at each probe hit]")
        if v.probe_error:
            parts.append(f"probe error: {v.probe_error[-500:]}")
        for p in probes:
            evs = v.events.get(p.name, [])
            parts.append(f"probe '{p.name}' at {p.attach}: {len(evs)} hit(s)")
            for e in evs[:15]:
                parts.append("  " + ", ".join(f"{k}={val}" for k, val in e.items()))
            if len(evs) > 15:
                parts.append(f"  ... {len(evs) - 15} more")
    if res.kernel_warnings:
        parts.append("\n[Kernel log]\n" + "\n".join(res.kernel_warnings[:10]))
    return "\n".join(parts)

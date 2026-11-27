"""Benchmark target specification.

A target is a kernel location plus an expected object state at that moment:

    - id: tcp_disconnect_listen
      file: net/ipv4/tcp.c
      line: 3301                # line that must be covered (KCOV)
      function: tcp_disconnect
      goal: >                   # natural-language goal given to every agent (both arms)
        When tcp_disconnect() runs, the socket must be in TCP_LISTEN.
      probe:                    # oracle: bpftrace probe evaluated on every execution
        attach: "kprobe:tcp_disconnect"
        record:
          state: "((struct sock *)arg0)->__sk_common.skc_state"
        predicate: "state == 10"
        mode: any               # any | all | first | last  (over probe hits)
      path_functions: [inet_shutdown]   # optional, reported in coverage summaries
      observe: []               # optional extra probes whose values the verifier sees
"""

from __future__ import annotations

from dataclasses import dataclass, field

import yaml

DEFAULT_FILTER = 'comm == "syz-executor"'


@dataclass
class Probe:
    name: str
    attach: str
    record: dict                     # name -> expr  OR name -> {"expr":..., "fmt": "%s"}
    predicate: str = ""
    mode: str = "any"
    filter: str = DEFAULT_FILTER

    def fields(self) -> list[tuple[str, str, str]]:
        out = []
        for k, v in self.record.items():
            if isinstance(v, dict):
                out.append((k, v["expr"], v.get("fmt", "%lld")))
            else:
                out.append((k, str(v), "%lld"))
        return out


@dataclass
class Target:
    id: str
    file: str
    line: int
    function: str
    goal: str
    probe: Probe | None = None
    observe: list[Probe] = field(default_factory=list)
    path_functions: list[str] = field(default_factory=list)
    require_pc: bool = True
    subsystem: str = ""
    notes: str = ""

    def short(self) -> str:
        return f"{self.id} ({self.file}:{self.line} in {self.function})"


def _probe(name: str, d: dict | None) -> Probe | None:
    if not d:
        return None
    if d.get("mode", "any") not in ("any", "all", "first", "last"):
        raise ValueError(f"probe {name}: bad mode {d.get('mode')}")
    return Probe(name=d.get("name", name), attach=d["attach"], record=d.get("record") or {},
                 predicate=d.get("predicate", ""), mode=d.get("mode", "any"),
                 filter=d.get("filter", DEFAULT_FILTER))


def load_targets(path: str) -> list[Target]:
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    items = raw["targets"] if isinstance(raw, dict) else raw
    out, seen = [], set()
    for d in items:
        if d.get("disabled"):
            continue
        t = Target(
            id=d["id"], file=d["file"], line=int(d["line"]), function=d["function"],
            goal=" ".join(str(d.get("goal", "")).split()),
            probe=_probe("goal", d.get("probe")),
            observe=[_probe(o.get("name", f"obs{i}"), o) for i, o in enumerate(d.get("observe") or [])],
            path_functions=list(d.get("path_functions") or []),
            require_pc=bool(d.get("require_pc", True)),
            subsystem=d.get("subsystem", ""), notes=d.get("notes", ""))
        if t.id in seen:
            raise ValueError(f"duplicate target id {t.id}")
        if t.probe and not t.probe.predicate:
            raise ValueError(f"target {t.id}: probe needs a predicate")
        seen.add(t.id)
        out.append(t)
    return out


def filter_targets(targets: list[Target], only_targets: list[str] | None = None) -> list[Target]:
    """Return the targets list, optionally restricted to a set of ids (original order)."""
    if not only_targets:
        return list(targets)
    wanted = [x.strip() for x in only_targets if str(x).strip()]
    if not wanted:
        return list(targets)
    have = {t.id for t in targets}
    missing = [i for i in wanted if i not in have]
    if missing:
        raise ValueError("unknown target id(s): " + ", ".join(missing))
    wanted_set = set(wanted)
    return [t for t in targets if t.id in wanted_set]

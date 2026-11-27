"""Draft targets and gold constraints from the ImplicitFuzz-dev fact base (data/facts/*.yaml).

For every operation with state facts it writes one *disabled* draft target:
  - file/line = the operation's (last) requires/forbids guard; move it to the first line of the success
    path after the guards, set the function and the probe, then remove `disabled: true`;
  - goal text built from the requires/forbids facts and the state meanings (states.yaml);
and a gold file targets/gold/<id>.yaml listing the operation's requires/forbids facts together with the
operations that establish each required state. Only facts you keep in the gold file count, so delete the
ones you do not confirm in the source (replay-verified facts are marked).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from .tools import function_source

_FN_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(")


def enclosing_function(kernel_src: str, rel: str, line: int) -> str:
    try:
        src, _, _ = function_source(kernel_src, rel, line)
    except OSError:
        return ""
    for ln in src.splitlines()[:8]:
        if ln.startswith((" ", "\t", "{", "}", "#", "/*", "*")):
            continue
        m = _FN_RE.search(ln)
        if m and m.group(1) not in ("if", "while", "for", "switch", "return", "sizeof"):
            return m.group(1)
    return ""


def _loc(fact: dict) -> tuple[str, int]:
    k = str(fact.get("kernel") or "")
    if ":" in k:
        f, _, ln = k.rpartition(":")
        try:
            return f, int(ln)
        except ValueError:
            pass
    return "", 0


def _when(w) -> str:
    if isinstance(w, dict):
        arg = w.get("arg", "?")
        for k, sym in (("equals", "=="), ("includes", "includes"), ("excludes", "excludes"), ("not_equals", "!=")):
            if k in w:
                return f"{arg} {sym} {w[k]}"
        return ", ".join(f"{k}={v}" for k, v in w.items())
    return str(w)


def _slug(op: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", op).strip("_").lower()


def draft(facts_files: list[str], states_file: str, kernel_src: str, out_targets: str, gold_dir: str,
          min_state_facts: int = 1) -> int:
    states = {}
    if states_file and Path(states_file).exists():
        for s in (yaml.safe_load(Path(states_file).read_text()) or {}).get("states", []):
            states[s["name"]] = s
    ops = []
    for f in facts_files:
        d = yaml.safe_load(Path(f).read_text()) or {}
        for op in d.get("operations", []):
            op["_subsystem"] = d.get("subsystem", Path(f).stem)
            ops.append(op)
    establishers: dict[str, list[str]] = {}
    for op in ops:
        for e in op.get("establishes") or []:
            if e.get("state"):
                establishers.setdefault(e["state"], []).append(op["op"])

    def meaning(state):
        s = states.get(state, {})
        return s.get("meaning", ""), s.get("field", "")

    targets, n_gold = [], 0
    for op in ops:
        req = [r for r in (op.get("requires") or []) if r.get("state")]
        forb = [r for r in (op.get("forbids") or []) if r.get("state")]
        if len(req) + len(forb) < min_state_facts:
            continue
        guards = [f for f in req + forb if _loc(f)[0]]
        if not guards:
            continue
        gfile, gline = max((_loc(f) for f in guards), key=lambda x: (x[0] == _loc(guards[0])[0], x[1]))
        fn = enclosing_function(kernel_src, gfile, gline) if kernel_src else ""
        parts = []
        for r in req:
            m, _ = meaning(r["state"])
            cond = f" (when {_when(r['when'])})" if r.get("when") else ""
            parts.append(f"{r['state']} holds{cond}" + (f": {m}" if m else ""))
        for r in forb:
            m, _ = meaning(r["state"])
            parts.append(f"{r['state']} does NOT hold (otherwise {r.get('errno', 'an error')})" + (f": {m}" if m else ""))
        goal = (f"{op['op']} passes its state checks and runs its success path, i.e. at that moment "
                + "; ".join(parts) + ".")
        n_verified = sum(1 for f in req + forb if f.get("validation") == "replay_passed")
        tid = _slug(op["op"])
        fields_hint = sorted({meaning(f["state"])[1] for f in req + forb if meaning(f["state"])[1]})
        targets.append({
            "id": tid, "disabled": True, "subsystem": op["_subsystem"], "file": gfile, "line": gline,
            "function": fn or "FILL_ME",
            "goal": goal,
            "probe": {"attach": f"kprobe:{fn or 'FILL_ME'}",
                      "record": {"FILL_ME": "FILL_ME (state fields: " + ", ".join(fields_hint) + ")"},
                      "predicate": "FILL_ME", "mode": "any"},
            "notes": (f"draft from fact base: {len(req)} requires, {len(forb)} forbids, {n_verified} replay-verified; "
                      f"line = last guard ({gfile}:{gline}) -> move to the first line of the success path"),
            "_rank": (n_verified, len(req) + len(forb)),
        })
        gold = []
        for r in req:
            m, _ = meaning(r["state"])
            how = establishers.get(r["state"], [])
            gold.append({"text": f"{r['state']} must hold before {op['op']}" + (f" ({m})" if m else "")
                         + (f"; established by {', '.join(how)}" if how else "")
                         + (f"; when {_when(r['when'])}" if r.get("when") else ""),
                         "category": "object_state", "kernel": r.get("kernel", ""),
                         "verified": r.get("validation") == "replay_passed"})
        for r in forb:
            m, _ = meaning(r["state"])
            gold.append({"text": f"{r['state']} must NOT hold when calling {op['op']} (else {r.get('errno', '?')})"
                         + (f" ({m})" if m else ""), "category": "object_state", "kernel": r.get("kernel", ""),
                         "verified": r.get("validation") == "replay_passed"})
        entry = [e for e in [op["op"]] if e]
        gold.append({"text": f"the program must invoke {entry[0]}", "category": "entry", "kernel": "",
                     "verified": True})
        gp = Path(gold_dir) / f"{tid}.yaml"
        gp.parent.mkdir(parents=True, exist_ok=True)
        gp.write_text("# DRAFT from the fact base. Keep only constraints you confirmed in the source.\n"
                      + yaml.safe_dump({"constraints": gold}, sort_keys=False, allow_unicode=True))
        n_gold += 1
    targets.sort(key=lambda t: t.pop("_rank"), reverse=True)
    Path(out_targets).parent.mkdir(parents=True, exist_ok=True)
    Path(out_targets).write_text(
        "# DRAFT targets from the ImplicitFuzz-dev fact base (all disabled). For each target you keep:\n"
        "#   1. move `line` to the first line of the success path after the guards;\n"
        "#   2. check `function`, write the probe (attach / record / predicate);\n"
        "#   3. remove `disabled: true`; run `ifz probe-test` with a hand-written seed.\n"
        "# Sorted by number of replay-verified facts.\n"
        + yaml.safe_dump({"targets": targets}, sort_keys=False, allow_unicode=True, width=110))
    print(f"wrote {len(targets)} draft targets -> {out_targets}; {n_gold} gold drafts -> {gold_dir}")
    return len(targets)

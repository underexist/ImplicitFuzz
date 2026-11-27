"""bpftrace probe script generation, output parsing and safe predicate evaluation."""

from __future__ import annotations

import ast
import re

from .targets import Probe

READY = "IFZ_READY"
MAX_EVENTS_PER_PROBE = 200


def build_script(probes: list[Probe]) -> str:
    """One bpftrace script for all probes. Each hit prints `IFZ|<name>|v1|v2...`."""
    if not probes:
        return ""
    lines = [f'BEGIN {{ printf("{READY}\\n"); }}']
    for p in probes:
        fs = p.fields()
        fmt = "|".join(f for _, _, f in fs)
        args = ", ".join(e for _, e, _ in fs)
        pred = f" /{p.filter}/" if p.filter else ""
        body = f'printf("IFZ|{p.name}|{fmt}\\n", {args});' if fs else f'printf("IFZ|{p.name}\\n");'
        lines.append(f"{p.attach}{pred} {{ {body} }}")
    return "\n".join(lines) + "\n"


def _conv(v: str):
    v = v.strip()
    try:
        return int(v, 0)
    except ValueError:
        return v


def parse_output(text: str, probes: list[Probe]) -> dict[str, list[dict]]:
    by_name = {p.name: p for p in probes}
    events: dict[str, list[dict]] = {p.name: [] for p in probes}
    for line in text.splitlines():
        if not line.startswith("IFZ|"):
            continue
        parts = line.split("|")
        name = parts[1] if len(parts) > 1 else ""
        p = by_name.get(name)
        if p is None or len(events[name]) >= MAX_EVENTS_PER_PROBE:
            continue
        keys = [k for k, _, _ in p.fields()]
        vals = parts[2:]
        if len(vals) > len(keys) and keys:  # a %s value contained '|'
            vals = vals[:len(keys) - 1] + ["|".join(vals[len(keys) - 1:])]
        events[name].append({k: _conv(v) for k, v in zip(keys, vals)})
    return events


_ALLOWED = (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not, ast.USub, ast.Invert,
            ast.BinOp, ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift, ast.Add, ast.Sub, ast.Mult,
            ast.Mod, ast.FloorDiv, ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In,
            ast.NotIn, ast.Name, ast.Load, ast.Constant, ast.Tuple, ast.List, ast.Set, ast.IfExp, ast.Call)
_FUNCS = {"bit": lambda x, n: (int(x) >> int(n)) & 1, "has": lambda x, m: (int(x) & int(m)) == int(m),
          "abs": abs, "len": len}


def compile_predicate(expr: str):
    tree = ast.parse(expr, mode="eval")
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED):
            raise ValueError(f"predicate uses disallowed syntax: {type(node).__name__}")
        if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id in _FUNCS):
            raise ValueError("only bit(), has(), abs(), len() calls are allowed in predicates")
    return compile(tree, "<predicate>", "eval")


def eval_predicate(code, values: dict) -> bool:
    try:
        return bool(eval(code, {"__builtins__": {}}, {**_FUNCS, **values}))  # noqa: S307 - AST-whitelisted
    except Exception:  # noqa: BLE001 - missing field / type error counts as not satisfied
        return False


def evaluate(probe: Probe, events: list[dict]) -> dict:
    code = compile_predicate(probe.predicate)
    results = [eval_predicate(code, e) for e in events]
    if not results:
        ok = False
    elif probe.mode == "any":
        ok = any(results)
    elif probe.mode == "all":
        ok = all(results)
    elif probe.mode == "first":
        ok = results[0]
    else:
        ok = results[-1]
    return {"hits": len(events), "satisfied": ok, "n_true": sum(results)}


_SAFE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def check_probe(p: Probe) -> list[str]:
    errs = []
    for k, _, _ in p.fields():
        if not _SAFE_NAME.match(k):
            errs.append(f"probe {p.name}: record name '{k}' must be an identifier")
    if p.predicate:
        try:
            compile_predicate(p.predicate)
        except (SyntaxError, ValueError) as e:
            errs.append(f"probe {p.name}: {e}")
    return errs

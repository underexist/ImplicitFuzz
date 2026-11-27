"""Read-only research tools over the kernel tree, kernel .config and syzkaller descriptions.

The same tool set is given to every agent in both arms, so tool access is not a
confound between free-text and structured handoff.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from .agent import Tool, ToolError, obj_schema

MAX_GREP_LINES = 120


class SourceTree:
    def __init__(self, root: str, label: str):
        self.root = Path(root).resolve() if root else None
        self.label = label

    def resolve(self, rel: str) -> Path:
        if self.root is None:
            raise ToolError(f"{self.label} path not configured")
        p = (self.root / rel.lstrip("/")).resolve()
        if self.root not in p.parents and p != self.root:
            raise ToolError("path escapes the source tree")
        if not p.exists():
            raise ToolError(f"no such file in {self.label}: {rel}")
        return p

    def read(self, rel: str, start: int = 1, end: int | None = None, max_lines: int = 400) -> str:
        p = self.resolve(rel)
        if p.is_dir():
            entries = sorted(os.listdir(p))[:300]
            return "\n".join(entries)
        lines = p.read_text(errors="replace").splitlines()
        start = max(1, int(start or 1))
        end = int(end) if end else min(len(lines), start + max_lines - 1)
        end = min(end, len(lines), start + max_lines - 1)
        out = [f"{i:6d}  {lines[i - 1]}" for i in range(start, end + 1)]
        hdr = f"// {rel} lines {start}-{end} of {len(lines)}"
        return hdr + "\n" + "\n".join(out)

    def grep(self, pattern: str, glob: str | None = None, sub: str = "", max_lines: int = MAX_GREP_LINES,
             fixed: bool = False) -> str:
        if self.root is None:
            raise ToolError(f"{self.label} path not configured")
        base = self.root / sub.lstrip("/") if sub else self.root
        if not base.exists():
            raise ToolError(f"no such path: {sub}")
        rg = shutil.which("rg")
        if rg:
            cmd = [rg, "-n", "--no-heading", "--max-columns", "300", "-M", "300"]
            if fixed:
                cmd.append("-F")
            if glob:
                cmd += ["-g", glob]
            cmd += ["-e", pattern, str(base)]
        else:
            cmd = ["grep", "-rnI"]
            if fixed:
                cmd.append("-F")
            else:
                cmd.append("-E")
            if glob:
                cmd += ["--include", glob]
            cmd += ["-e", pattern, str(base)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            raise ToolError("grep timed out; narrow the pattern or add a glob/path")
        if proc.returncode not in (0, 1):
            raise ToolError(proc.stderr.strip()[:500] or "grep failed")
        root_s = str(self.root) + "/"
        lines = [ln.replace(root_s, "", 1) for ln in proc.stdout.splitlines()]
        if not lines:
            return "no matches"
        more = len(lines) - max_lines
        text = "\n".join(lines[:max_lines])
        if more > 0:
            text += f"\n... {more} more matches; refine the pattern or restrict the path/glob"
        return text


def make_research_tools(kernel_src: str, kernel_config: str, syz_dir: str) -> list[Tool]:
    ksrc = SourceTree(kernel_src, "kernel")
    syz = SourceTree(os.path.join(syz_dir, "sys", "linux") if syz_dir else "", "syzkaller sys/linux")

    def read_kernel_file(a):
        return ksrc.read(a["path"], a.get("start_line", 1), a.get("end_line"))

    def grep_kernel(a):
        return ksrc.grep(a["pattern"], a.get("glob"), a.get("path", ""), fixed=bool(a.get("fixed_string")))

    def find_definition(a):
        sym = a["symbol"]
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", sym):
            raise ToolError("symbol must be a C identifier")
        pats = [
            rf"^[A-Za-z_].*[ *]{sym}\(",                 # function definition / prototype at col 0
            rf"^\s*(struct|union|enum)\s+{sym}\s*\{{",   # type definition
            rf"^#\s*define\s+{sym}\b",                  # macro
            rf"^\s*{sym}\s*=",                           # enum constant with explicit value
        ]
        out = []
        for p in pats:
            r = ksrc.grep(p, "*.[ch]", a.get("path", ""), max_lines=30)
            if r != "no matches":
                out.append(r)
        return "\n".join(out) if out else "no matches"

    def kconfig_grep(a):
        if not kernel_config or not Path(kernel_config).exists():
            raise ToolError("kernel .config not configured")
        rx = re.compile(a["pattern"], re.I)
        lines = [ln for ln in Path(kernel_config).read_text(errors="replace").splitlines() if rx.search(ln)]
        return "\n".join(lines[:200]) if lines else "no matches"

    def syz_grep(a):
        return syz.grep(a["pattern"], a.get("glob") or None, a.get("path", ""), fixed=bool(a.get("fixed_string")))

    def read_syz_file(a):
        return syz.read(a["path"], a.get("start_line", 1), a.get("end_line"))

    path_p = {"type": "string", "description": "Path relative to the tree root"}
    return [
        Tool("read_kernel_file", "Read lines of a kernel source file (max 400 lines per call); a directory path lists it.",
             obj_schema({"path": path_p, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}, ["path"]),
             read_kernel_file),
        Tool("grep_kernel", "Regex search in the kernel tree (ripgrep syntax). Restrict with 'path' (subdir) and 'glob' (e.g. '*.c').",
             obj_schema({"pattern": {"type": "string"}, "path": {"type": "string"}, "glob": {"type": "string"},
                         "fixed_string": {"type": "boolean"}}, ["pattern"]), grep_kernel),
        Tool("find_definition", "Find where a C function, struct/union/enum, macro or enum constant is defined in the kernel.",
             obj_schema({"symbol": {"type": "string"}, "path": {"type": "string"}}, ["symbol"]), find_definition),
        Tool("kconfig_grep", "Search the target kernel's .config (e.g. 'CONFIG_TLS').",
             obj_schema({"pattern": {"type": "string"}}, ["pattern"]), kconfig_grep),
        Tool("syz_grep", "Regex search in syzkaller syscall descriptions (sys/linux/*.txt) and test seeds (sys/linux/test/).",
             obj_schema({"pattern": {"type": "string"}, "path": {"type": "string"}, "glob": {"type": "string"},
                         "fixed_string": {"type": "boolean"}}, ["pattern"]), syz_grep),
        Tool("read_syz_file", "Read lines of a syzkaller description or test seed under sys/linux/.",
             obj_schema({"path": path_p, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}, ["path"]),
             read_syz_file),
    ]


def function_source(kernel_src: str, rel: str, line: int, max_lines: int = 250) -> tuple[str, int, int]:
    """Best-effort extraction of the C function enclosing `line` (column-0 brace heuristic).

    Returns (annotated_text, start_line, end_line)."""
    p = Path(kernel_src) / rel
    lines = p.read_text(errors="replace").splitlines()
    n = len(lines)
    line = max(1, min(line, n))
    start = line
    while start > 1 and not lines[start - 1].startswith("{"):
        if lines[start - 1].startswith("}") and start != line:
            break
        start -= 1
    # back up over the signature lines
    sig = start
    while sig > 1 and lines[sig - 2].strip() and not lines[sig - 2].startswith(("}", "#", "/*", " *", "*/")) \
            and not lines[sig - 2].rstrip().endswith(";"):
        sig -= 1
        if start - sig > 6:
            break
    end = line
    while end < n and not lines[end - 1].startswith("}"):
        end += 1
    if end - sig > max_lines:
        sig = max(sig, line - max_lines // 2)
        end = min(end, sig + max_lines)
    return "\n".join(lines[sig - 1:end]), sig, end

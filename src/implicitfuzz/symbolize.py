"""KCOV PC symbolization (addr2line, inline frames) and coverage summaries.

syz-execprog -coverfile already writes previous-instruction PCs, so they can be
fed to addr2line directly.
"""

from __future__ import annotations

import re
import subprocess
import threading
from pathlib import Path

from .targets import Target
from .tools import function_source

Frame = tuple[str, str, int]          # (function, file relative to kernel src, line)
_SENTINEL = 0x0
_LOC_RE = re.compile(r"^(.*?):(\d+|\?)")


class Symbolizer:
    def __init__(self, vmlinux: str, addr2line: str = "addr2line", kernel_src: str = ""):
        self.vmlinux = vmlinux
        self.addr2line = addr2line
        self.kernel_src = str(Path(kernel_src).resolve()) + "/" if kernel_src else ""
        self.cache: dict[int, list[Frame]] = {}
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None

    def _start(self):
        self._proc = subprocess.Popen([self.addr2line, "-a", "-f", "-i", "-e", self.vmlinux],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)

    def _norm(self, path: str) -> str:
        if self.kernel_src and path.startswith(self.kernel_src):
            path = path[len(self.kernel_src):]
        while path.startswith("./"):
            path = path[2:]
        return path

    def symbolize(self, pcs: list[int]) -> dict[int, list[Frame]]:
        with self._lock:
            todo = sorted({pc for pc in pcs if pc not in self.cache})
            for i in range(0, len(todo), 5000):
                self._batch(todo[i:i + 5000])
            return {pc: self.cache.get(pc, []) for pc in pcs}

    def _batch(self, pcs: list[int]) -> None:
        if not pcs:
            return
        if self._proc is None or self._proc.poll() is not None:
            self._start()
        assert self._proc and self._proc.stdin and self._proc.stdout
        self._proc.stdin.write("".join(f"0x{pc:x}\n" for pc in pcs) + f"0x{_SENTINEL:x}\n")
        self._proc.stdin.flush()
        cur: int | None = None
        pending_func: str | None = None
        while True:
            line = self._proc.stdout.readline()
            if not line:
                raise RuntimeError("addr2line exited unexpectedly")
            line = line.rstrip("\n")
            if line.startswith("0x") and pending_func is None:
                addr = int(line, 16)
                if addr == _SENTINEL:
                    # consume the sentinel's '??' / '??:0' pair
                    self._proc.stdout.readline()
                    self._proc.stdout.readline()
                    return
                cur = addr
                self.cache[cur] = []
                continue
            if pending_func is None:
                pending_func = line
                continue
            m = _LOC_RE.match(line)
            if cur is not None and m and m.group(2) != "?" and pending_func != "??":
                self.cache[cur].append((pending_func, self._norm(m.group(1)), int(m.group(2))))
            pending_func = None

    def close(self):
        if self._proc:
            self._proc.kill()


def _file_match(a: str, b: str) -> bool:
    return a == b or a.endswith("/" + b) or b.endswith("/" + a)


def coverage_facts(target: Target, cover: dict[str, list[int]], sym: Symbolizer | None) -> dict:
    """Arm-independent facts about one execution's coverage."""
    all_pcs = sorted({pc for pcs in cover.values() for pc in pcs})
    facts = {"n_pcs": len(all_pcs), "target_hit": False, "target_hit_calls": [], "fn_lines": [],
             "file_functions": {}, "path_functions": {f: False for f in target.path_functions},
             "symbolized": sym is not None}
    if sym is None or not all_pcs:
        return facts
    frames = sym.symbolize(all_pcs)
    fn_lines, file_funcs = set(), {}
    hit_calls = set()
    path_set = set(target.path_functions)
    for call, pcs in cover.items():
        for pc in pcs:
            for func, f, ln in frames.get(pc, []):
                if func in path_set:
                    facts["path_functions"][func] = True
                if _file_match(f, target.file):
                    file_funcs[func] = file_funcs.get(func, 0) + 1
                    if func == target.function:
                        fn_lines.add(ln)
                    if ln == target.line:
                        facts["target_hit"] = True
                        hit_calls.add(call)
    facts["fn_lines"] = sorted(fn_lines)
    facts["file_functions"] = dict(sorted(file_funcs.items(), key=lambda kv: -kv[1])[:40])
    facts["target_hit_calls"] = sorted(hit_calls, key=lambda c: (len(c), c))
    return facts


def annotated_function(kernel_src: str, target: Target, covered_lines: list[int]) -> str:
    """Target function source with coverage markers: '>>' covered, '!!' target line."""
    try:
        src, start, end = function_source(kernel_src, target.file, target.line)
    except OSError:
        return "(source unavailable)"
    cov = set(covered_lines)
    out = []
    for i, text in enumerate(src.splitlines()):
        ln = start + i
        mark = ">>" if ln in cov else "  "
        if ln == target.line:
            mark = "!!" if ln in cov else "XX"
        out.append(f"{mark}{ln:6d}  {text}")
    legend = ("// '>>' = line covered, '!!' = TARGET line covered, 'XX' = TARGET line NOT covered, "
              "blank = not covered (or no KCOV callback on that line)")
    return legend + "\n" + "\n".join(out)

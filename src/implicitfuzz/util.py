"""Small shared helpers: JSONL logging, truncation, time."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Iterator

_write_lock = threading.Lock()


def now() -> float:
    return time.time()


def iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts if ts is not None else time.time()))


def ensure_dir(p: str | os.PathLike) -> Path:
    path = Path(p)
    path.mkdir(parents=True, exist_ok=True)
    return path


def append_jsonl(path: str | os.PathLike, record: dict) -> None:
    """Thread-safe append of one JSON record per line."""
    line = json.dumps(record, ensure_ascii=False, default=str)
    with _write_lock:
        ensure_dir(Path(path).parent)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def read_jsonl(path: str | os.PathLike) -> Iterator[dict]:
    if not Path(path).exists():
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue


def write_json(path: str | os.PathLike, obj: Any) -> None:
    ensure_dir(Path(path).parent)
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, default=str)
    os.replace(tmp, path)


def read_json(path: str | os.PathLike) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def truncate(text: str, max_chars: int, note: str = "truncated") -> str:
    if text is None:
        return ""
    if len(text) <= max_chars:
        return text
    head = max_chars * 2 // 3
    tail = max_chars - head
    return f"{text[:head]}\n...[{note}: {len(text) - max_chars} chars omitted]...\n{text[-tail:]}"


def chunks(seq: list, n: int) -> Iterable[list]:
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def extract_json_block(text: str) -> Any:
    """Parse JSON from an LLM reply that may wrap it in ```json fences or prose."""
    if text is None:
        raise ValueError("empty reply")
    s = text.strip()
    if "```" in s:
        parts = s.split("```")
        for part in parts[1::2]:
            body = part
            if body.lstrip().lower().startswith("json"):
                body = body.lstrip()[4:]
            try:
                return json.loads(body)
            except json.JSONDecodeError:
                continue
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    # Fall back to the outermost {...} or [...] span.
    for open_c, close_c in (("{", "}"), ("[", "]")):
        start, end = s.find(open_c), s.rfind(close_c)
        if start != -1 and end > start:
            try:
                return json.loads(s[start:end + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError("no JSON object found in reply")

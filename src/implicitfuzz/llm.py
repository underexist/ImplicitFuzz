"""Minimal OpenAI-compatible chat client with tool calling.

Works with Gemini's OpenAI-compatible endpoint (same models as syz-aflow), vLLM,
DeepSeek, OpenAI, etc. Stdlib only, so nothing extra to install on the server.
"""

from __future__ import annotations

import json
import random
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[dict]           # [{"id", "name", "arguments": dict, "raw_arguments": str}]
    prompt_tokens: int
    completion_tokens: int
    raw_message: dict                # assistant message to append to the conversation
    finish_reason: str = ""
    latency: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLMError(RuntimeError):
    pass


class LLMClient:
    """Thread-safe client; a global semaphore caps concurrent requests."""

    def __init__(self, base_url: str, api_key: str, model: str, *, temperature: float | None = None,
                 max_output_tokens: int = 8192, timeout: int = 600, max_retries: int = 8,
                 concurrency: int = 6, extra_body: dict | None = None):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.timeout = timeout
        self.max_retries = max_retries
        self.extra_body = extra_body or {}
        self._sem = threading.Semaphore(max(1, concurrency))

    def with_model(self, model: str) -> "LLMClient":
        c = LLMClient.__new__(LLMClient)
        c.__dict__.update(self.__dict__)
        c.model = model or self.model
        return c

    def chat(self, messages: list[dict], tools: list[dict] | None = None, *,
             max_tokens: int | None = None, tool_choice: str | None = None,
             response_json: bool = False) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens or self.max_output_tokens,
        }
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if tools:
            body["tools"] = tools
            if tool_choice:
                body["tool_choice"] = tool_choice
        if response_json:
            body["response_format"] = {"type": "json_object"}
        body.update(self.extra_body)
        data = json.dumps(body).encode()
        url = f"{self.base_url}/chat/completions"
        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url, data=data, method="POST", headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            })
            t0 = time.time()
            try:
                with self._sem:
                    with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                        payload = json.loads(resp.read().decode())
                return self._parse(payload, time.time() - t0)
            except urllib.error.HTTPError as e:
                detail = e.read().decode(errors="replace")[:2000]
                last_err = LLMError(f"HTTP {e.code}: {detail}")
                if e.code not in (408, 409, 429, 500, 502, 503, 504):
                    # 400 with a too-long context etc. is not retryable.
                    raise last_err
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError, OSError) as e:
                last_err = LLMError(f"{type(e).__name__}: {e}")
            except LLMError as e:  # malformed response
                last_err = e
            sleep = min(120.0, (2 ** attempt) + random.random() * 2)
            time.sleep(sleep)
        raise LLMError(f"LLM request failed after {self.max_retries + 1} attempts: {last_err}")

    @staticmethod
    def _parse(payload: dict, latency: float) -> LLMResponse:
        try:
            choice = payload["choices"][0]
        except (KeyError, IndexError, TypeError):
            raise LLMError(f"malformed response: {str(payload)[:500]}")
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        if isinstance(content, list):  # some providers return content parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else dict(raw)
            except json.JSONDecodeError:
                args = {"__invalid_json__": raw}
            calls.append({"id": tc.get("id") or f"call_{len(calls)}", "name": fn.get("name", ""),
                          "arguments": args, "raw_arguments": raw if isinstance(raw, str) else json.dumps(raw)})
        usage = payload.get("usage") or {}
        raw_message: dict[str, Any] = {"role": "assistant", "content": content}
        if calls:
            # Keep the provider's tool_call objects verbatim: Gemini attaches thought signatures
            # (extra_content.google.thought_signature) that must be sent back on the next turn.
            raw_calls = []
            for tc, c in zip(msg.get("tool_calls") or [], calls):
                tc = dict(tc)
                tc["id"] = c["id"]
                tc.setdefault("type", "function")
                raw_calls.append(tc)
            raw_message["tool_calls"] = raw_calls
        for k in ("extra_content", "reasoning_content"):
            if msg.get(k):
                raw_message[k] = msg[k]
        return LLMResponse(
            content=content, tool_calls=calls,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            raw_message=raw_message, finish_reason=choice.get("finish_reason") or "", latency=latency)


@dataclass
class FakeLLM:
    """Scripted LLM for dry runs and tests.

    `script` is called with (messages, tools) and returns (content, tool_calls[list of (name, args)]).
    """
    script: Callable[[list[dict], list[dict] | None], tuple[str, list[tuple[str, dict]]]]
    model: str = "fake"
    calls: list = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def with_model(self, model: str) -> "FakeLLM":
        return self

    def chat(self, messages, tools=None, *, max_tokens=None, tool_choice=None, response_json=False) -> LLMResponse:
        content, tcalls = self.script(messages, tools)
        with self._lock:
            self.calls.append(len(messages))
            n = len(self.calls)
        calls = [{"id": f"fake_{n}_{i}", "name": name, "arguments": args, "raw_arguments": json.dumps(args)}
                 for i, (name, args) in enumerate(tcalls)]
        raw = {"role": "assistant", "content": content}
        if calls:
            raw["tool_calls"] = [{"id": c["id"], "type": "function",
                                  "function": {"name": c["name"], "arguments": c["raw_arguments"]}} for c in calls]
        prompt_tokens = sum(len(str(m.get("content", ""))) for m in messages) // 4
        return LLMResponse(content=content, tool_calls=calls, prompt_tokens=prompt_tokens,
                           completion_tokens=len(content) // 4 + 10, raw_message=raw)


def make_client(cfg) -> LLMClient:
    from .config import Config
    assert isinstance(cfg, Config)
    key = cfg.api_key()
    if not key:
        raise SystemExit(f"environment variable {cfg.llm.api_key_env} is not set")
    return LLMClient(cfg.llm.base_url, key, cfg.llm.model, temperature=cfg.llm.temperature,
                     max_output_tokens=cfg.llm.max_output_tokens, timeout=cfg.llm.request_timeout,
                     max_retries=cfg.llm.max_retries, concurrency=cfg.llm.concurrency,
                     extra_body=cfg.llm.extra_body)


def make_judge_client(cfg) -> LLMClient:
    import os
    base = cfg.llm.judge_base_url or cfg.llm.base_url
    key_env = cfg.llm.judge_api_key_env or cfg.llm.api_key_env
    key = os.environ.get(key_env, "")
    if not key:
        raise SystemExit(f"environment variable {key_env} is not set (judge)")
    return LLMClient(base, key, cfg.llm.judge_model or cfg.llm.model, temperature=0.0,
                     max_output_tokens=cfg.llm.max_output_tokens, timeout=cfg.llm.request_timeout,
                     max_retries=cfg.llm.max_retries, concurrency=cfg.llm.concurrency)

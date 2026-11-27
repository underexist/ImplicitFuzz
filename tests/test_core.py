import json
import os
import stat
import textwrap

import pytest

from implicitfuzz.agent import Agent, Tool, ToolError, obj_schema
from implicitfuzz.analysis.stats import fisher_exact, mcnemar_exact
from implicitfuzz.budget import Budget
from implicitfuzz.constraints import SchemaError, validate_handoff
from implicitfuzz.llm import FakeLLM, LLMClient
from implicitfuzz.probes import build_script, compile_predicate, evaluate, parse_output
from implicitfuzz.symbolize import Symbolizer
from implicitfuzz.targets import Probe
from implicitfuzz.tools import function_source
from implicitfuzz.util import extract_json_block
from implicitfuzz.vm import ExecResult, parse_remote_output


def test_extract_json_block():
    assert extract_json_block('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json_block('Sure! {"a": [1, 2]} done') == {"a": [1, 2]}
    with pytest.raises(ValueError):
        extract_json_block("no json here")


def test_validate_handoff():
    h, warn = validate_handoff({"constraints": [
        {"id": "C1", "category": "object_state", "object": "sock", "how_to_satisfy": "listen()",
         "depends_on": ["C9"], "syscalls": "listen"}]})
    assert h["constraints"][0]["syscalls"] == ["listen"]
    assert h["constraints"][0]["depends_on"] == []
    assert warn
    with pytest.raises(SchemaError):
        validate_handoff({"constraints": []})
    with pytest.raises(SchemaError):
        validate_handoff({"constraints": [{"id": "C1", "object": ""}]})


def test_probe_script_and_eval():
    p = Probe(name="goal", attach="kprobe:tcp_disconnect",
              record={"state": "((struct sock *)arg0)->__sk_common.skc_state", "comm": {"expr": "comm", "fmt": "%s"}},
              predicate="state == 10 and has(flags_or_zero, 0)" if False else "state == 10")
    s = build_script([p])
    assert "BEGIN" in s and 'printf("IFZ|goal|%lld|%s\\n"' in s and '/comm == "syz-executor"/' in s
    ev = parse_output("noise\nIFZ|goal|7|a\nIFZ|goal|10|x|y\n", [p])["goal"]
    assert ev == [{"state": 7, "comm": "a"}, {"state": 10, "comm": "x|y"}]
    assert evaluate(p, ev)["satisfied"] is True
    p.mode = "first"
    assert evaluate(p, ev)["satisfied"] is False
    assert evaluate(p, [])["satisfied"] is False


def test_predicate_sandbox():
    with pytest.raises(ValueError):
        compile_predicate("__import__('os').system('x')")
    with pytest.raises(ValueError):
        compile_predicate("state.__class__")
    code = compile_predicate("bit(flags, 3) == 1 and state in (1, 10)")
    assert eval(code, {"__builtins__": {}}, {"bit": lambda x, n: (x >> n) & 1, "flags": 8, "state": 10})


def test_parse_remote_output():
    out = textwrap.dedent("""\
        @@IFZ PROBE_READY
        @@IFZ RC 0
        @@IFZ EPOUT
        executed programs: 1
        @@IFZ EPERR
        2026/11/27 10:00:00 CALL 0: signal 12, coverage 30 errno 0
        2026/11/27 10:00:00 CALL 1: signal 3, coverage 9 errno 22 unfinished
        @@IFZ BTOUT
        IFZ|goal|10
        @@IFZ BTERR
        @@IFZ DMESG
        [   12.3] WARNING: CPU: 0 PID: 1 at net/ipv4/tcp.c:100 foo
        @@IFZ COV cov_prog1.0
        0xffffffff81000001
        0xffffffff81000002
        @@IFZ COV cov_prog1.1
        0xffffffff81000003
        @@IFZ END
        """)
    r = ExecResult(vm="t")
    parse_remote_output(out, r)
    assert r.ok and r.probe_ready and r.returncode == 0
    assert [c["errno"] for c in r.calls] == [0, 22]
    assert r.cover == {"0": [0xffffffff81000001, 0xffffffff81000002], "1": [0xffffffff81000003]}
    assert r.probe_text == "IFZ|goal|10"
    assert r.kernel_warnings and "WARNING" in r.kernel_warnings[0]
    assert "EINVAL" in r.call_summary(3) and "not executed" in r.call_summary(3)


def test_parse_error_detection():
    out = "@@IFZ RC 1\n@@IFZ EPOUT\n@@IFZ EPERR\nfailed to parse program from prog.syz: unknown syscall foo\n@@IFZ END\n"
    r = ExecResult(vm="t")
    parse_remote_output(out, r)
    assert not r.ok and "unknown syscall" in r.parse_error


def test_symbolizer_with_fake_addr2line(tmp_path):
    fake = tmp_path / "addr2line"
    fake.write_text(textwrap.dedent("""\
        #!/usr/bin/env python3
        import sys
        for line in sys.stdin:
            a = int(line.strip(), 16)
            print("0x%016x" % a, flush=True)
            if a == 0:
                print("??"); print("??:0", flush=True); continue
            if a == 0x10:
                print("inlined_fn"); print("/k/include/x.h:5")
            print("outer_fn"); print("/k/net/a.c:%d (discriminator 2)" % (a & 0xff), flush=True)
        """))
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    s = Symbolizer("vmlinux", str(fake), "/k")
    res = s.symbolize([0x10, 0x22])
    assert res[0x10] == [("inlined_fn", "include/x.h", 5), ("outer_fn", "net/a.c", 16)]
    assert res[0x22] == [("outer_fn", "net/a.c", 34)]
    assert s.symbolize([0x22])[0x22] == [("outer_fn", "net/a.c", 34)]  # cached, process reused
    s.close()


def test_function_source(tmp_path):
    (tmp_path / "f.c").write_text("int a;\n\nstatic int\nfoo(int x)\n{\n\tif (x)\n\t\treturn 1;\n\treturn 0;\n}\n")
    src, start, end = function_source(str(tmp_path), "f.c", 7)
    assert start == 3 and end == 9 and "foo(int x)" in src



def test_budget_zero_execution_caps_do_not_exhaust():
    """Extractor sets max_executions=max_parse_errors=0 so it cannot run programs.
    That must not trip exhausted() at the start of the research loop."""
    b = Budget(max_tokens=10 ** 6, max_executions=0, max_parse_errors=0, max_wall_seconds=1000)
    assert b.exhausted() == ""
    assert b.can_execute() is False

    # Positive caps still mean "stop when used up".
    used = Budget(max_tokens=10 ** 6, max_executions=2, max_parse_errors=3, max_wall_seconds=1000)
    assert used.exhausted() == ""
    assert used.can_execute() is True
    used.executions = 2
    assert used.exhausted() == "executions"
    assert used.can_execute() is False

    parse = Budget(max_tokens=10 ** 6, max_executions=2, max_parse_errors=3, max_wall_seconds=1000)
    parse.parse_errors = 3
    assert parse.exhausted() == "parse_errors"
    assert parse.can_execute() is False

    under = Budget(max_tokens=10 ** 6, max_executions=2, max_parse_errors=3, max_wall_seconds=1000)
    under.executions = 1
    under.parse_errors = 2
    assert under.exhausted() == ""
    assert under.can_execute() is True


def test_agent_zero_execution_cap_does_not_prompt_budget_exhausted():
    """Fake read-only extraction: first request has no BUDGET EXHAUSTED; after one
    read-only tool call the agent can continue to a next round."""
    seen = {"n": 0, "first_has_budget": None}

    def script(messages, tools):
        seen["n"] += 1
        blob = "\n".join(m.get("content") or "" for m in messages if isinstance(m.get("content"), str))
        if seen["n"] == 1:
            seen["first_has_budget"] = "BUDGET EXHAUSTED" in blob
            return "", [("read_kernel_file", {"path": "io_uring/io_uring.c"})]
        return "", [("research_done", {})]

    b = Budget(max_tokens=10 ** 6, max_executions=0, max_parse_errors=0, max_wall_seconds=1000)
    agent = Agent(FakeLLM(script), "extractor", "sys", [
        Tool("read_kernel_file", "read-only", obj_schema({"path": {"type": "string"}}, ["path"]),
             lambda a: "ok: source text"),
        Tool("research_done", "", obj_schema({}), lambda a: "ok", terminal=True)], b)
    r = agent.run("go")
    assert seen["first_has_budget"] is False
    assert r.stop_reason == "terminal"
    assert r.iterations == 2
    assert all("BUDGET EXHAUSTED" not in (m.get("content") or "") for m in r.messages if m["role"] == "user")
    assert b.can_execute() is False


def test_agent_loop_terminal_and_budget():
    calls = {"n": 0}

    def script(messages, tools):
        calls["n"] += 1
        if calls["n"] == 1:
            return "", [("echo", {"x": "hi"})]
        if calls["n"] == 2:
            return "", [("done", {"answer": "bad"})]
        return "", [("done", {"answer": "42"})]

    def done(a):
        if a["answer"] != "42":
            raise ToolError("wrong")
        return a["answer"]
    b = Budget(10 ** 6, 10, 10, 1000)
    agent = Agent(FakeLLM(script), "t", "sys", [
        Tool("echo", "", obj_schema({"x": {"type": "string"}}, ["x"]), lambda a: a["x"]),
        Tool("done", "", obj_schema({"answer": {"type": "string"}}, ["answer"]), done, terminal=True)], b)
    r = agent.run("go")
    assert r.stop_reason == "terminal" and r.final_value == "42" and r.iterations == 3
    assert b.tokens_by_role["t"] > 0
    tool_msgs = [m for m in r.messages if m["role"] == "tool"]
    assert tool_msgs[1]["content"].startswith("error: wrong")

    b2 = Budget(1, 10, 10, 1000)  # exhausted immediately -> one grace call
    agent2 = Agent(FakeLLM(lambda m, t: ("", [("done", {"answer": "42"})])), "t", "sys",
                   [Tool("done", "", obj_schema({"answer": {"type": "string"}}), done, terminal=True)], b2)
    b2.tokens = 5
    r2 = agent2.run("go")
    assert r2.stop_reason == "terminal"
    assert "BUDGET EXHAUSTED" in r2.messages[2]["content"]


def test_llm_parse():
    payload = {"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{\"a\": 1}"}}]},
        "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    r = LLMClient._parse(payload, 0.1)
    assert r.tool_calls[0]["arguments"] == {"a": 1} and r.total_tokens == 15
    assert r.raw_message["tool_calls"][0]["function"]["name"] == "f"
    payload["choices"][0]["message"]["tool_calls"][0]["extra_content"] = {"google": {"thought_signature": "sig"}}
    r = LLMClient._parse(payload, 0.1)
    assert r.raw_message["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "sig"


def test_stats():
    assert mcnemar_exact(0, 0) == 1.0
    assert abs(mcnemar_exact(0, 6) - 0.03125) < 1e-9
    assert abs(fisher_exact(3, 1, 1, 3) - 0.4857142857) < 1e-6


def test_dry_run(tmp_path):
    from implicitfuzz.dryrun import dry_run
    dry_run(tmp_path)
    assert (tmp_path / "run" / "analysis" / "REPORT.md").exists()


def test_repair_text_and_audit(tmp_path):
    from implicitfuzz.analysis.judges import score_audit
    from implicitfuzz.analysis.stats import spearman
    from implicitfuzz.repair import RESTORE_HEADER, build_repaired_text
    t = build_repaired_text("note", [{"text": "flags bit0 clear"}])
    assert RESTORE_HEADER in t and "- flags bit0 clear" in t
    p = tmp_path / "a.csv"
    p.write_text("arm,judge,human\nft,absent,absent\nft,full,full\nst,full,partial\nst,absent,full\n")
    r = score_audit(str(p))
    assert r["n"] == 4 and r["agreement_3way"] == 0.5 and r["agreement_absent_vs_present"] == 0.75
    assert abs(spearman([1, 2, 3, 4], [10, 20, 30, 40]) - 1.0) < 1e-9


def test_qemu_command_and_facts_draft(tmp_path):
    import yaml
    from implicitfuzz.config import QemuConfig, VMConfig
    from implicitfuzz.facts_targets import draft
    from implicitfuzz.vm import QemuExecutor
    q = QemuConfig(bin="qemu", kernel="bz", initrd="ird", base_port=2000, workdir=str(tmp_path), accel="tcg")
    ex = QemuExecutor(3, VMConfig(backend="qemu", count=4, qemu=q))
    cmd = " ".join(ex.command())
    assert "-initrd ird" in cmd and "hostfwd=tcp:127.0.0.1:2003-:22" in cmd and "-accel tcg" in cmd
    assert not ex.running()
    facts = {"subsystem": "io_uring", "operations": [
        {"op": "io_uring_enter", "requires": [], "establishes": [],
         "forbids": [{"state": "ring.disabled", "errno": "EBADFD", "kernel": "io_uring/io_uring.c:3192",
                      "validation": "replay_passed"}]},
        {"op": "io_uring_register$IORING_REGISTER_ENABLE_RINGS", "requires": [], "forbids": [],
         "establishes": []},
        {"op": "io_uring_setup", "requires": [], "forbids": [],
         "establishes": [{"state": "ring.disabled", "kernel": "io_uring/io_uring.c:306"}]}]}
    (tmp_path / "f.yaml").write_text(yaml.safe_dump(facts))
    (tmp_path / "s.yaml").write_text(yaml.safe_dump({"states": [{"name": "ring.disabled", "meaning": "R_DISABLED",
                                                                "field": "io_ring_ctx.flags"}]}))
    n = draft([str(tmp_path / "f.yaml")], str(tmp_path / "s.yaml"), "", str(tmp_path / "t.yaml"), str(tmp_path / "g"))
    assert n == 1
    t = yaml.safe_load((tmp_path / "t.yaml").read_text())["targets"][0]
    assert t["disabled"] and t["file"] == "io_uring/io_uring.c" and t["line"] == 3192 and "EBADFD" in t["goal"]
    g = yaml.safe_load((tmp_path / "g" / "io_uring_enter.yaml").read_text())["constraints"]
    assert g[0]["verified"] and "must NOT hold" in g[0]["text"]

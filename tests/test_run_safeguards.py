"""SeedGen target filter, model-cache reuse, and completion exit status."""

from __future__ import annotations

import json
from types import SimpleNamespace
from pathlib import Path

import pytest
import yaml

from implicitfuzz.budget import Budget
from implicitfuzz.run_compat import (
    IncompatibleRunError,
    arm_completion_errors,
    record_evaluable,
    seedgen_completion_errors,
    seedgen_pre_model_failure,
    write_config_snapshot,
)
from implicitfuzz.seedgen_baseline import collect, prepare, run
from implicitfuzz.targets import Target, filter_targets
from implicitfuzz.util import append_jsonl, write_json
from implicitfuzz.vm import ExecResult, decode_ssh_output, finalize_exec_result


def _budget():
    return Budget(max_tokens=1000, max_executions=60, max_parse_errors=80, max_wall_seconds=100)


def _llm_cfg(model: str, out: Path, targets: Path, reps: int = 3, base_input: str = ""):
    return SimpleNamespace(
        path="cfg.yaml",
        out=out,
        llm=SimpleNamespace(model=model, base_url="https://api.deepseek.com"),
        budget=_budget(),
        experiment=SimpleNamespace(targets=str(targets), reps=reps, arms=["ft", "st"]),
        seedgen=SimpleNamespace(base_input=base_input, shared_workdir=""),
    )


def _targets_yaml(path: Path, ids=("t1", "t2", "t3")) -> Path:
    items = [{"id": i, "file": "io_uring/io_uring.c", "line": 3192, "function": "io_uring_enter",
              "goal": "goal", "probe": {"attach": "kprobe:x", "record": {"a": "1"}, "predicate": "a == 1"}}
             for i in ids]
    path.write_text(yaml.safe_dump({"targets": items}))
    return path


def test_filter_targets_unknown_id():
    ts = [Target(id="t1", file="a.c", line=1, function="f", goal="g")]
    assert [t.id for t in filter_targets(ts, None)] == ["t1"]
    assert [t.id for t in filter_targets(ts, ["t1"])] == ["t1"]
    with pytest.raises(ValueError, match="unknown target"):
        filter_targets(ts, ["t1", "missing"])


def test_seedgen_prepare_and_collect_honor_targets_and_reps(tmp_path):
    targets = _targets_yaml(tmp_path / "targets.yaml")
    base = tmp_path / "base.json"
    base.write_text(json.dumps({
        "Syzkaller": "/syz", "KernelRepo": "https://example", "KernelCommit": "abc",
        "KernelConfig": "@/cfg", "Image": "/img", "Type": "qemu",
        "VM": {}, "TargetOS": "linux", "TargetArch": "amd64",
    }))
    out = tmp_path / "run"
    cfg = _llm_cfg("deepseek-flash", out, targets, reps=3, base_input=str(base))
    prepare(cfg, only_targets=["t2"], only_reps=[0])
    tasks = list((out / "seedgen" / "rep0" / "tasks").glob("*.json"))
    assert [p.stem for p in tasks] == ["t2"]
    assert not (out / "seedgen" / "rep1").exists()
    # A leftover task from a 30-target prepare must not be silently kept.
    leftover = out / "seedgen" / "rep0" / "tasks" / "t1.json"
    leftover.write_text("{}")
    with pytest.raises(SystemExit, match="unexpected files"):
        prepare(cfg, only_targets=["t2"], only_reps=[0])
    leftover.unlink()

    # collect should ignore an off-list trajectory and report the missing selected record.
    traj = out / "seedgen" / "rep0" / "workdir" / "trajectories" / "success"
    traj.mkdir(parents=True)
    write_json(traj / "t1.json", {"id": "t1", "state": "success", "outputs": {"SeedSyz": "x"}})
    results = collect(cfg, only_targets=["t2"], only_reps=[0])
    assert results == []
    errs = seedgen_completion_errors(results, ["t2"], [0])
    assert any("seedgen" in e and "t2" in e for e in errs)


def test_seedgen_subprocess_nonzero_is_surfaced():
    # run() itself returns the subprocess rc; unit-test the aggregation contract.
    assert seedgen_completion_errors(
        [{"target": "t2", "rep": 0}],
        [SimpleNamespace(id="t2")],
        [0],
    ) == []
    assert seedgen_completion_errors([], [SimpleNamespace(id="t2")], [0])


def test_refuse_snapshot_and_extraction_from_other_model(tmp_path):
    targets = _targets_yaml(tmp_path / "targets.yaml", ids=("t1",))
    ts = [Target(id="t1", file="a.c", line=1, function="f", goal="g")]
    out = tmp_path / "run"
    out.mkdir()
    pro = _llm_cfg("deepseek-v4-pro", out, targets, reps=1)
    write_config_snapshot(out, pro, ts, ["ft", "st"], 1)
    snap = json.loads((out / "config_snapshot.json").read_text())
    assert snap["llm_model"] == "deepseek-v4-pro"

    flash = _llm_cfg("deepseek-flash", out, targets, reps=1)
    with pytest.raises(IncompatibleRunError, match="deepseek-v4-pro"):
        write_config_snapshot(out, flash, ts, ["ft", "st"], 1)
    # Snapshot must not be rewritten to the new model.
    snap2 = json.loads((out / "config_snapshot.json").read_text())
    assert snap2["llm_model"] == "deepseek-v4-pro"

    cached = out / "extraction"
    cached.mkdir()
    write_json(cached / "t1__rep0.json", {"target": "t1", "rep": 0, "llm_model": "deepseek-v4-pro"})
    from implicitfuzz.extractor import extraction_path
    rec = {"target": "t1", "rep": 0, "llm_model": "deepseek-v4-pro"}
    from implicitfuzz.run_compat import refuse_model_mismatch, configured_model
    with pytest.raises(IncompatibleRunError, match="deepseek-v4-pro"):
        refuse_model_mismatch(configured_model(flash), rec.get("llm_model"), "extraction")


def test_refuse_unlabeled_extraction_reuse(tmp_path):
    from implicitfuzz.run_compat import refuse_model_mismatch
    with pytest.raises(IncompatibleRunError, match="no llm_model"):
        refuse_model_mismatch("deepseek-flash", None, "extraction x")


def test_arm_completion_errors_are_hard_failures(tmp_path):
    out = tmp_path / "run"
    (out / "results").mkdir(parents=True)
    append_jsonl(out / "status.jsonl", {"ev": "task_crash", "arm": "ft", "target": "t1", "rep": 0})
    append_jsonl(out / "status.jsonl", {"ev": "skip_no_extraction", "arm": "st", "target": "t1", "rep": 0})
    ts = [SimpleNamespace(id="t1")]
    errors = arm_completion_errors(out, ts, ["ft", "st"], 1)
    evs = " ".join(errors)
    assert "task_crash" in evs and "skip_no_extraction" in evs
    assert "missing record: arm=ft" in evs and "missing record: arm=st" in evs
    write_json(out / "results" / "ft__t1__rep0.json", {"task": "ft__t1__rep0"})
    write_json(out / "results" / "st__t1__rep0.json", {"task": "st__t1__rep0"})
    errors2 = arm_completion_errors(out, ts, ["ft", "st"], 1)
    assert any("task_crash" in e for e in errors2)
    assert any("skip_no_extraction" in e for e in errors2)
    assert not any(e.startswith("missing record") for e in errors2)


def test_generator_positive_execution_budget_still_works():
    b = Budget(max_tokens=10 ** 6, max_executions=2, max_parse_errors=80, max_wall_seconds=1000)
    assert b.exhausted() == "" and b.can_execute() is True
    b.executions = 1
    assert b.exhausted() == "" and b.can_execute() is True
    b.executions = 2
    assert b.exhausted() == "executions" and b.can_execute() is False


def test_exec_rc0_without_call_records_is_not_ok():
    res = ExecResult(vm="vm0", returncode=0, stdout_tail="ok", stderr_tail="", calls=[], cover={})
    res.ok = True
    finalize_exec_result(res, "getpid()\n")
    assert res.ok is False
    assert res.returncode == 0
    res2 = ExecResult(vm="vm0", returncode=0, stdout_tail="", stderr_tail="", calls=[], cover={})
    res2.ok = True
    finalize_exec_result(res2, "\n")
    assert res2.ok is True
    res3 = ExecResult(vm="vm0", returncode=0, stdout_tail="", stderr_tail="",
                      calls=[{"idx": 0, "ok": True}], cover={"0": [1]})
    finalize_exec_result(res3, "getpid()\n")
    assert res3.ok is True


def test_seedgen_pre_model_error_is_not_evaluable():
    rec = {"arm": "seedgen", "state": "error", "seed_syz": "", "tokens": 0,
           "error": "git fetch --force --tags 8efdd6c6 exit 128", "final_program": ""}
    assert seedgen_pre_model_failure(rec) is True
    assert record_evaluable(rec) is False
    ran = dict(rec, tokens=100, error="", state="giveup")
    assert seedgen_pre_model_failure(ran) is False
    assert record_evaluable(ran) is True


def test_guest_without_call_records_is_not_evaluable():
    rec = {
        "arm": "ft", "n_executions": 1,
        "executions": [{"oracle": {"executed": False, "n_pcs": 0}}],
        "final_online": {"executed": False},
        "final_program": "getpid()",
    }
    assert record_evaluable(rec) is False
    rec["executions"][0]["oracle"]["executed"] = True
    rec["final_online"]["executed"] = True
    assert record_evaluable(rec) is True


def test_seedgen_run_refilters_prepared_tasks(tmp_path):
    from unittest.mock import patch

    targets = _targets_yaml(tmp_path / "targets.yaml")
    base = tmp_path / "base.json"
    base.write_text(json.dumps({
        "Syzkaller": "/syz", "KernelRepo": "https://example", "KernelCommit": "abc",
        "KernelConfig": "@/cfg", "Image": "/img", "Type": "qemu",
        "VM": {}, "TargetOS": "linux", "TargetArch": "amd64",
    }))
    out = tmp_path / "run"
    cfg = _llm_cfg("deepseek-flash", out, targets, reps=1, base_input=str(base))
    cfg.seedgen = SimpleNamespace(
        base_input=str(base), shared_workdir="", syz_aflow="/bin/true",
        provider="dummy", parallel=1, token_limit=100, model="deepseek-flash",
        extra_args=[], syz_env="", env={},
    )
    prepare(cfg, only_targets=["t1", "t2"], only_reps=[0])
    seen = {}

    class FakePopen:
        def __init__(self, cmd, **kwargs):
            seen["cmd"] = cmd
            inp = Path(cmd[cmd.index("-input") + 1])
            seen["input_dir"] = inp
            seen["tasks"] = sorted(p.name for p in inp.glob("*.json"))
            self.pid = 0
            self.returncode = 0

        def poll(self):
            return 0

    with patch("implicitfuzz.seedgen_baseline.subprocess.Popen", FakePopen):
        rc = run(cfg, reps=[0], only_targets=["t2"])
    assert rc == 0
    assert seen["tasks"] == ["t2.json"]
    assert seen["input_dir"].name == "tasks-selected"
    original = {p.name for p in (out / "seedgen" / "rep0" / "tasks").glob("*.json")}
    assert original == {"t1.json", "t2.json"}


def test_seedgen_collect_merges_instead_of_overwrite(tmp_path):
    targets = _targets_yaml(tmp_path / "targets.yaml")
    base = tmp_path / "base.json"
    base.write_text(json.dumps({
        "Syzkaller": "/syz", "KernelRepo": "https://example", "KernelCommit": "abc",
        "KernelConfig": "@/cfg", "Image": "/img", "Type": "qemu",
        "VM": {}, "TargetOS": "linux", "TargetArch": "amd64",
    }))
    out = tmp_path / "run"
    cfg = _llm_cfg("deepseek-flash", out, targets, reps=1, base_input=str(base))
    prepare(cfg, only_targets=["t1", "t2"], only_reps=[0])
    traj = out / "seedgen" / "rep0" / "workdir" / "trajectories" / "success"
    traj.mkdir(parents=True)
    write_json(traj / "t1.json", {"id": "t1", "state": "success", "outputs": {"SeedSyz": "a()"}})
    write_json(traj / "t2.json", {"id": "t2", "state": "success", "outputs": {"SeedSyz": "b()"}})
    collect(cfg, only_targets=["t1", "t2"], only_reps=[0])
    write_json(traj / "t2.json", {"id": "t2", "state": "success", "outputs": {"SeedSyz": "c()"}})
    collect(cfg, only_targets=["t2"], only_reps=[0])
    recs = {r["target"]: r for r in json.loads((out / "seedgen" / "results.json").read_text())}
    assert set(recs) == {"t1", "t2"}
    assert recs["t1"]["seed_syz"] == "a()"
    assert recs["t2"]["seed_syz"] == "c()"


def test_seedgen_partial_collect_does_not_hide_missing_this_round(tmp_path):
    """An old results.json row must not satisfy completeness for this collect --targets."""
    targets = _targets_yaml(tmp_path / "targets.yaml")
    base = tmp_path / "base.json"
    base.write_text(json.dumps({
        "Syzkaller": "/syz", "KernelRepo": "https://example", "KernelCommit": "abc",
        "KernelConfig": "@/cfg", "Image": "/img", "Type": "qemu",
        "VM": {}, "TargetOS": "linux", "TargetArch": "amd64",
    }))
    out = tmp_path / "run"
    cfg = _llm_cfg("deepseek-flash", out, targets, reps=1, base_input=str(base))
    prepare(cfg, only_targets=["t1", "t2"], only_reps=[0])
    write_json(out / "seedgen" / "results.json", [
        {"arm": "seedgen", "target": "t1", "rep": 0, "seed_syz": "a()", "state": "success"},
        {"arm": "seedgen", "target": "t2", "rep": 0, "seed_syz": "old()", "state": "success"},
    ])
    this_round = collect(cfg, only_targets=["t2"], only_reps=[0])
    assert this_round == []
    errs = seedgen_completion_errors(this_round, ["t2"], [0])
    assert any("t2" in e for e in errs)
    saved = {r["target"]: r for r in json.loads((out / "seedgen" / "results.json").read_text())}
    assert saved["t1"]["seed_syz"] == "a()"
    assert "t2" not in saved


def test_decode_ssh_output_replaces_invalid_utf8():
    # Byte 0x91 appeared in formal-guest bpftrace/syz-execprog SSH output.
    raw = b"@@IFZ EPOUT\nCALL 0: ok\n" + bytes([0x91]) + b"\n@@IFZ END\n"
    text = decode_ssh_output(raw)
    assert "@@IFZ EPOUT" in text
    assert "@@IFZ END" in text
    assert "\ufffd" in text or "\x91" not in text
    assert decode_ssh_output(None) == ""
    assert decode_ssh_output("already text") == "already text"

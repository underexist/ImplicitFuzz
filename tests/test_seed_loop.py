from implicitfuzz.feedback.loop import run_fact_loop
from tests.test_seed_planner import _candidate, _db


def _executor(pos, neg, signal):
    def coverage(program):
        return 19 if "@fd_index=0x1" in program else 0

    return coverage(pos), coverage(neg)


def test_fact_loop_plans_renders_executes_and_returns_evidence_refs():
    view = run_fact_loop(
        [_candidate()],
        _db(),
        _executor,
        kernel_build_identity="bzImage@test",
    )
    assert len(view) == 1
    row = view[0]
    assert row["candidate_id"] == "read_fixed_file"
    assert row["execution_status"] == "verified"
    assert row["final_confidence"] == "execution_verified"
    assert row["evidence_refs"]["prior_write"] == [91]
    assert row["pos_coverage"] == 19 and row["neg_coverage"] == 0


def test_fact_loop_does_not_execute_without_writer_evidence():
    calls = []

    def executor(*args):
        calls.append(args)
        return 1, 0

    view = run_fact_loop(
        [_candidate()],
        _db(writer=False),
        executor,
        kernel_build_identity="bzImage@test",
    )
    assert view[0]["execution_status"] == "unplanned"
    assert view[0]["final_confidence"] == "high"
    assert "missing_prior_write_evidence" in view[0]["reason"]
    assert calls == []

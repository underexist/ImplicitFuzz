import importlib.util
import json
from pathlib import Path

from tests.test_seed_planner import _candidate, _db


def _load_runner():
    path = Path(__file__).parents[1] / "execverify" / "run_fact_feedback_loop.py"
    spec = importlib.util.spec_from_file_location("run_fact_feedback_loop", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_run_candidates_uses_fact_loop_and_writes_calibrated_view(tmp_path):
    runner = _load_runner()
    conn = _db()
    db = tmp_path / "facts.db"
    conn.commit()
    dest = __import__("sqlite3").connect(db)
    conn.backup(dest)
    dest.close()
    conn.close()
    candidate = tmp_path / "candidate.json"
    candidate.write_text(json.dumps(_candidate()))
    out = tmp_path / "view.json"

    def executor(pos, neg, signal):
        return (19, 0)

    view = runner.run_candidates(
        str(db), [str(candidate)], executor=executor,
        kernel_identity="bzImage@test", out_path=str(out),
    )
    assert view[0]["execution_status"] == "verified"
    assert view[0]["evidence_refs"]["prior_write"] == [91]
    saved = json.loads(out.read_text())
    assert saved[0]["candidate_id"] == "read_fixed_file"

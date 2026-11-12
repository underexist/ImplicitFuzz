import importlib.util
import json
import sqlite3
from pathlib import Path

from tests.test_seed_planner import _candidate, _db


def _load_cli():
    path = Path(__file__).parents[1] / "scripts" / "build_seed_plan.py"
    spec = importlib.util.spec_from_file_location("build_seed_plan_cli", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_seed_plan_cli_emits_plan_and_rendered_pair(tmp_path, capsys):
    conn = _db()
    conn.commit()
    db = tmp_path / "facts.db"
    dest = sqlite3.connect(db)
    conn.backup(dest)
    dest.close()
    conn.close()
    candidate = tmp_path / "candidate.json"
    candidate.write_text(json.dumps(_candidate()))

    cli = _load_cli()
    assert cli.main(["--db", str(db), "--candidate", str(candidate)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["plan"]["target_field"] == "io_ring_ctx.nr_user_files"
    assert output["assembly"]["template_family"] == "fixed_file"
    assert "@fd_index=0x1" in output["assembly"]["pos"]

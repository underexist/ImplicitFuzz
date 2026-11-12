import json, sys
sys.path.insert(0, "scripts")
from run_multimodel import judge_stage, score_stage


def test_judge_stage_writes_per_model_runs(tmp_path):
    bundles = tmp_path / "bundles"; bundles.mkdir()
    json.dump({"instructions": "x", "target_gate": {}, "predicate_schema": {}},
              open(bundles / "g1.json", "w"))
    calls = []
    def fake_runner(model, bundle):
        calls.append((model, bundle.get("target_gate")))
        return {"terms": [{"class": "premise"}], "abstain": False, "_parse_ok": True, "_model": model}
    out = tmp_path / "runs"
    res = judge_stage(str(bundles), ["deepseek-v4-flash", "deepseek-v4-pro"], str(out), runner=fake_runner)
    assert res["deepseek-v4-flash"]["g1"] == "ok" and len(calls) == 2
    saved = json.load(open(out / "deepseek-v4-flash" / "g1.json"))
    assert saved["terms"][0]["class"] == "premise"


def test_score_stage_accepts_extra_baseline_without_run_directory(tmp_path):
    bundles = tmp_path / "bundles"; bundles.mkdir()
    labels = tmp_path / "labels"; labels.mkdir()
    runs = tmp_path / "runs"; (runs / "deepseek-v4-flash").mkdir(parents=True)
    bundle = {
        "target_gate": {"function": "f"}, "code_slices": [{"text": "x->flag"}],
        "field_clues": ["x->flag"],
        "ledger": [{"semantic_op": "write", "access_path_symbolic": "s.flag"}],
    }
    json.dump(bundle, open(bundles / "g1.json", "w"))
    json.dump({"terms": [{"class": "premise", "field_ref": "s.flag"}], "abstain": False},
              open(labels / "g1.json", "w"))
    json.dump({"terms": [{"class": "premise", "field_ref": "s.flag"}], "abstain": False},
              open(runs / "deepseek-v4-flash" / "g1.json", "w"))
    scored = score_stage(
        str(runs), str(labels), ["deepseek-v4-flash"], [], None,
        extra_runs={"claude-opus-baseline": {"g1": {"terms": [], "abstain": True}}},
        bundles_dir=str(bundles),
    )
    assert "claude-opus-baseline" in scored["per_model"]

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from implicitfuzz.cli import main

from implicitfuzz.analysis.evidence import fingerprint, replay_label, summarize_evidence
from implicitfuzz.util import append_jsonl, write_json


class TestEvidence(TestCase):
    def test_archived_evidence(self):
        with TemporaryDirectory() as work:
            self.check_archive(Path(work))

    def check_archive(self, tmp_path):
        run = dict(executed=True, pc_hit=True, state_ok=True, goal_ok=True)
        joint = dict(call_instance="r0/call-3", object="queue-1")
        review = dict(index=0, run_hash=fingerprint(run), label="hit", evidence="trace:8,11",
                      at_registered_time=True, pc=joint, state=joint)
        assert replay_label(run, None) == "unknown"
        assert replay_label(run, {**review, "state": dict(joint, object="queue-2")}) == "unknown"
        assert replay_label(run, {**review, "state": dict(joint, call_instance="r0/call-4")}) == "unknown"
        assert replay_label(run, {**review, "at_registered_time": False}) == "unknown"
        assert replay_label(run, {**review, "label": "miss"}) == "unknown"
        with self.assertRaisesRegex(ValueError, "different record"):
            replay_label(dict(run, vm_error="lost"), review)

        key = dict(target="toy", rep=0)
        reviews = []
        for arm in ("ft", "ftr", "ftx"):
            write_json(tmp_path / "reverify" / f"{arm}.json", dict(key, arm=arm, runs=[run] * 3))
            for index in (0, 1):
                item = dict(review, **key, arm=arm, index=index)
                if arm != "ftr":
                    item.update(label="miss", all_candidates_excluded=True, evidence="all events linked to other object")
                reviews.append(item)
        append_jsonl(tmp_path / "status.jsonl", dict(key, rep=1, arm="ft", ev="start"))
        write_json(tmp_path / "results/timeout.json", dict(key, rep=2, arm="ft", stop_reason="budget:wall", final_program=""))
        ex = dict(key, transcript=[{"content": "A is full"}], ft={"text": ""}, st={"text": "A is full"})
        write_json(tmp_path / "extraction/toy__rep0.json", ex)
        write_json(tmp_path / "repair/plan.json", [dict(key, restored=[{"text": "A is full"}])])
        config = tmp_path / "config.yaml"
        config.write_text(f"experiment:\n  out_dir: {tmp_path}\n")
        self.assertEqual(main(["analyze", "-c", str(config), "--evidence-only"]), 0)
        base = summarize_evidence(tmp_path)
        assert base["arms"]["ft"]["outcomes"] == {"unknown": 1, "incomplete": 1, "timeout": 1}
        assert base["repair"]["net_gain"] is None
        evidence = dict(key, constraint="A is full", input_hash=base["inputs"][0]["input_hash"], correct=True,
                        source="documented", message=0, quote="A is full", ft="absent", st="full")
        path = tmp_path / "review.json"
        write_json(path, dict(replays=reviews, constraints=[evidence]))
        report = summarize_evidence(tmp_path, path)
        assert report["arms"]["ft"]["observed_started"] == 3
        assert report["repair"]["repair_only"] == 1
        assert report["repair"]["net_gain"] == 1
        assert report["provenance"]["ft"]["documented/absent"] == 1
        write_json(path, dict(replays=reviews, constraints=[dict(evidence, quote="not in the record")]))
        with self.assertRaisesRegex(ValueError, "quote not found"):
            summarize_evidence(tmp_path, path)

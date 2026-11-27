from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from implicitfuzz.cli import main
from implicitfuzz.analysis.review_protocol import ArchiveCitations

from implicitfuzz.analysis.evidence import fingerprint, replay_label, summarize_evidence
from implicitfuzz.util import append_jsonl, write_json


class TestEvidence(TestCase):
    def test_archived_evidence(self):
        with TemporaryDirectory() as work:
            self.check_archive(Path(work))

    def check_archive(self, tmp_path):
        run = dict(executed=True, pc_hit=True, state_ok=True, goal_ok=True)
        raw = b"candidate observation"
        (tmp_path / "trace.txt").write_bytes(raw)
        ref = dict(file="trace.txt", line=1, quote="observation", sha256=sha256(raw).hexdigest())
        citations = ArchiveCitations(tmp_path)
        joint = dict(call_instance="r0/call-3", object="queue-1", ref=ref)
        review = dict(index=0, run_hash=fingerprint(run), label="hit", evidence="trace:8,11",
                      at_registered_time=True, pc=joint, state=joint)
        assert replay_label(run, review, citations) == "hit"
        assert replay_label(run, {**review, "pc": dict(joint, ref={})}, citations) == "unknown"
        assert replay_label(run, {**review, "state": dict(joint, ref=dict(ref, line=2))}, citations) == "unknown"
        assert replay_label(run, None) == "unknown"
        assert replay_label(run, {**review, "state": dict(joint, object="queue-2")}, citations) == "unknown"
        assert replay_label(run, {**review, "state": dict(joint, call_instance="r0/call-4")}, citations) == "unknown"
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
                    item.update(label="miss", all_candidates_excluded=True, exclusion_ref=ref, evidence="all events linked to other object")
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
                        kind="necessary", kind_basis="test specification", source="documented", message=0, quote="A is full", ft="absent", st="full")
        path = tmp_path / "review.json"
        write_json(path, dict(replays=reviews, constraints=[evidence]))
        report = summarize_evidence(tmp_path, path)
        verified = tmp_path / "analysis/evidence_summary.json"
        saved = verified.read_bytes()
        summarize_evidence(tmp_path)
        assert verified.read_bytes() == saved
        assert (tmp_path / "analysis/evidence_index.json").is_file()
        assert report["review_hash"] == fingerprint(dict(replays=reviews, constraints=[evidence]))
        assert report["arms"]["ft"]["observed_started"] == 3
        assert report["repair"]["repair_only"] == 1
        assert report["repair"]["net_gain"] == 1
        assert report["provenance"]["ft"]["documented/absent"] == 1
        write_json(path, dict(replays=reviews, constraints=[dict(evidence, quote="not in the record")]))
        with self.assertRaisesRegex(ValueError, "quote not found"):
            summarize_evidence(tmp_path, path)

    def test_paired_statistics_and_strata(self):
        from implicitfuzz.analysis.review_protocol import paired_table, target_tables
        rows = {}
        for n in range(6):
            rows["st", "a", n] = "valid"
            rows["ft", "a", n] = "unknown"
        rows["st", "b", 0] = rows["ft", "b", 0] = "timeout"
        rows["ft", "b", 1] = "valid"
        table = paired_table(rows)
        self.assertEqual((table["st_only"], table["neither"], table["unmatched_ft"]), (6, 1, 1))
        self.assertEqual(table["st_minus_ft"], 6 / 7)
        self.assertEqual(table["exact_mcnemar_p"], 0.03125)
        counts = target_tables(rows, {"a": {"pc_implies_state": "no", "basis": "example source"}})
        self.assertEqual(counts["no"]["paired"], 6)
        self.assertEqual(counts["unregistered"]["paired"], 1)
        self.assertIsNone(counts["yes"]["exact_mcnemar_p"])

    def test_prospective_freeze_and_resume(self):
        from implicitfuzz.analysis.frozen_plan import freeze_plan, read_frozen_manifest
        from implicitfuzz.util import read_json
        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            key = dict(target="example", rep=0)
            raw = b"all complete calls excluded"
            (out / "trace").write_bytes(raw)
            ref = dict(file="trace", line=1, quote=raw.decode(), sha256=sha256(raw).hexdigest())
            run = dict(executed=True, pc_hit=False)
            rp = out / "reverify/ft__example__rep0.json"
            write_json(rp, dict(key, arm="ft", runs=[run] * 3))
            write_json(out / "extraction/example__rep0.json",
                       dict(key, ft={}, st={}, transcript=[dict(content="required X")]))
            base = summarize_evidence(out)
            reviewed = dict(key, constraint="X", input_hash=base["inputs"][0]["input_hash"],
                            correct=True, source="documented", message=0, quote="required X", ft="absent",
                            st="full", kind="necessary", kind_basis="example source")
            votes = [dict(key, index=i, arm="ft", run_hash=fingerprint(run), label="miss", evidence="trace",
                          all_candidates_excluded=True, exclusion_ref=ref) for i in (0, 1)]
            notes, selection = out / "review.json", out / "approved.json"
            write_json(notes, dict(replays=votes, constraints=[reviewed]))
            write_json(selection, [dict(key, restored=[dict(text="other")])])
            with self.assertRaisesRegex(ValueError, "unreviewed"):
                freeze_plan(out, selection, notes)
            write_json(selection, [dict(key, restored=[dict(text="X")])])
            dest = freeze_plan(out, selection, notes)
            self.assertEqual(read_frozen_manifest(out)["plan"], read_json(selection))
            with self.assertRaisesRegex(ValueError, "already exists"):
                freeze_plan(out, selection, notes)
            write_json(rp, dict(key, arm="ft", runs=[]))
            with self.assertRaisesRegex(ValueError, "changed"):
                read_frozen_manifest(out)
            dest.unlink()
            append_jsonl(out / "status.jsonl", dict(key, arm="ftx", ev="start"))
            with self.assertRaisesRegex(ValueError, "retrospectively"):
                freeze_plan(out, selection, notes)

    def test_first_candidate_needs_its_own_evidence(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            key = dict(target="example", rep=0, arm="st")
            run = dict(executed=True, pc_hit=True, state_ok=True)
            write_json(out / "results/x.json", dict(key, executions=[dict(id="P1", oracle=run)], final_program="x"))
            write_json(out / "reverify/x.json", dict(key, runs=[run] * 3))
            raw = b"first execution observation"
            (out / "first").write_bytes(raw)
            ref = dict(file="first", line=1, quote="observation", sha256=sha256(raw).hexdigest())
            observation = dict(call_instance="3", object="A", ref=ref)
            vote = dict(key, program_id="P1", run_hash=fingerprint(run), label="hit", evidence="trace",
                        pc=observation, state=observation, at_registered_time=True)
            path = out / "r.json"
            write_json(path, dict(first_candidates=[vote]))
            report = summarize_evidence(out, path)
            self.assertEqual(report["first_vs_final_single_observation"]["st"]["hit/unknown"], 1)
            self.assertEqual(report["tasks"][0]["status"], "unknown")
            write_json(path, dict(first_candidates=[dict(vote, program_id="P2")]))
            with self.assertRaisesRegex(ValueError, "mismatch"):
                summarize_evidence(out, path)


def test_infra_fault_excluded_from_method_comparison(tmp_path):
    from implicitfuzz.analysis.evidence import summarize_evidence
    out = Path(tmp_path)
    execs = [{"id": "p0", "oracle": {"executed": False, "n_pcs": 0, "pc_hit": False, "state_ok": False, "goal_ok": False}}]
    for arm in ("ft", "st"):
        write_json(out / "results" / f"{arm}__x__rep0.json", dict(
            arm=arm, target="x", rep=0, stop_reason="terminal",
            final_program="getpid()", n_executions=1, executions=execs,
            final_online={"executed": False},
        ))
    write_json(out / "seedgen" / "results.json", [dict(
        arm="seedgen", target="x", rep=0, state="error", seed_syz="",
        tokens=0, error="git fetch exit 128", final_program="",
    )])
    report = summarize_evidence(out)
    assert report["arms"]["ft"]["outcomes"] == {"infra_fault": 1}
    assert report["arms"]["st"]["outcomes"] == {"infra_fault": 1}
    assert report["arms"]["seedgen"]["outcomes"] == {"infra_fault": 1}
    assert report["ft_st"]["paired"] == 0
    assert report["ft_st"]["neither"] == 0
    assert len(report["infra_faults"]) == 3
    # A model that ran and produced no seed is a method outcome, not infra.
    write_json(out / "seedgen" / "results.json", [dict(
        arm="seedgen", target="x", rep=0, state="giveup", seed_syz="",
        tokens=100, error="", final_program="",
    )])
    report = summarize_evidence(out)
    assert report["arms"]["seedgen"]["outcomes"] == {"no_output": 1}
    assert report["arms"]["seedgen"]["confirmed_rate"] == 0


def test_unevaluable_seedgen_rates_are_null_on_both_paths(tmp_path):
    """A pre-model SeedGen failure plus a zero-replay record is unevaluable, not 0% success."""
    from types import SimpleNamespace
    from implicitfuzz.analysis.evidence import summarize_evidence
    from implicitfuzz.analysis.stats import summarize
    from implicitfuzz.util import write_json

    out = Path(tmp_path)
    write_json(out / "seedgen" / "results.json", [dict(
        arm="seedgen", target="x", rep=0, state="error", seed_syz="",
        tokens=0, error="git fetch exit 128", final_program="", evaluable=False,
        pc_success=False, give_up=False, duration_s=1,
    )])
    write_json(out / "reverify" / "seedgen__x__rep0.json", dict(
        arm="seedgen", target="x", rep=0, runs=[],
        goal_ok_majority=False, pc_hit_majority=False, goal_ok_any=False,
    ))
    evidence = summarize_evidence(out)
    assert evidence["arms"]["seedgen"]["outcomes"] == {"infra_fault": 1}
    assert evidence["arms"]["seedgen"]["planned"] == 1
    assert evidence["arms"]["seedgen"]["evaluable"] == 0
    assert evidence["arms"]["seedgen"]["success"] == 0
    assert evidence["arms"]["seedgen"]["confirmed_rate"] is None
    assert evidence["arms"]["seedgen"]["valid_seed_rate"] is None

    default = summarize(SimpleNamespace(out=out))
    arm = default["arms"]["seedgen"]
    assert arm["planned"] == 1
    assert arm["evaluable"] == 0
    assert arm["success"] == 0
    assert arm["confirmed_rate"] is None
    assert arm["valid_seed_rate"] is None


def test_reverify_all_vm_errors_are_unevaluable_not_neither(tmp_path):
    """Generation ran, but every reverify VM faulted: not a method 'neither' pair."""
    from types import SimpleNamespace
    from implicitfuzz.analysis.evidence import summarize_evidence
    from implicitfuzz.analysis.stats import summarize
    from implicitfuzz.util import write_json

    out = Path(tmp_path)
    execs = [{"id": "p0", "verifier_goal_satisfied": False, "kernel_warnings": [],
              "oracle": {"executed": True, "n_pcs": 3, "pc_hit": False, "goal_ok": False}}]
    faulted = [{"executed": False, "vm_error": "qemu lost", "pc_hit": False, "goal_ok": False}] * 3
    for arm in ("ft", "st"):
        write_json(out / "results" / f"{arm}__x__rep0.json", dict(
            arm=arm, target="x", rep=0, stop_reason="terminal",
            final_program="getpid()", n_executions=1, n_parse_errors=0,
            executions=execs, final_online={"executed": True, "goal_ok": False},
            any_goal_ok=False, any_pc_hit=False, give_up=False,
            budget={"tokens": 10, "elapsed": 1, "tokens_by_role": {}},
            first_goal=None, evaluable=True,
        ))
        write_json(out / "reverify" / f"{arm}__x__rep0.json", dict(
            arm=arm, target="x", rep=0, runs=faulted,
            goal_ok_majority=False, pc_hit_majority=False, goal_ok_any=False,
        ))
    evidence = summarize_evidence(out)
    assert evidence["arms"]["ft"]["outcomes"] == {"reverify_unevaluable": 1}
    assert evidence["arms"]["st"]["outcomes"] == {"reverify_unevaluable": 1}
    assert evidence["arms"]["ft"]["evaluable"] == 0
    assert evidence["arms"]["ft"]["confirmed_rate"] is None
    assert evidence["ft_st"]["paired"] == 0
    assert evidence["ft_st"]["neither"] == 0
    assert len(evidence["reverify_unevaluable"]) == 2

    default = summarize(SimpleNamespace(out=out))
    assert default["arms"]["ft"]["evaluable"] == 0
    assert default["arms"]["ft"]["valid_seed_rate"] is None
    assert default["arms"]["st"]["valid_seed_rate"] is None
    pair = default["tests"]["st_vs_ft"]["valid_seed"]
    assert pair["n"] == 0
    assert pair["neither"] == 0

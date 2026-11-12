from dataclasses import replace

from implicitfuzz.feedback.assemble import assemble_progs
from implicitfuzz.feedback.preflight import validate_assembled_pair, validate_seed_plan
from tests.test_feedback_assemble import _seed_plan


def test_seed_plan_preflight_requires_evidence_and_control_path():
    result = validate_seed_plan(_seed_plan())
    assert result["passed"] is True
    assert result["checks"] == [
        "field_identity",
        "prior_write_evidence",
        "user_control_path",
        "counterfactual_values",
    ]

    bad = replace(_seed_plan(), evidence_refs={"prior_write": []})
    result = validate_seed_plan(bad)
    assert result["passed"] is False
    assert "prior_write_evidence" in result["failed"]


def test_assembled_pair_is_single_counterfactual():
    asm = assemble_progs(_seed_plan())
    result = validate_assembled_pair(asm)
    assert result["passed"] is True
    assert result["difference"] == {"field": "sqe->fd", "pos": 1, "neg": 5}

    bad = dict(asm)
    bad["neg"] = bad["neg"].replace("@fd_index=0x5", "@fd_index=0x1")
    result = validate_assembled_pair(bad)
    assert result["passed"] is False
    assert result["reason"] == "missing_single_counterfactual"

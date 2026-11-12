from implicitfuzz.feedback.update import (
    classify_execution,
    classify_outcome,
    rerank,
    update_confidence,
)


def test_classify_outcome():
    assert classify_outcome(19, 0) == "verified"          # pos >> neg
    assert classify_outcome(0, 19) == "contradicted"      # opposite direction
    assert classify_outcome(8, 8) == "undecidable"        # pos ~= neg -> NOT demote
    assert classify_outcome(9, 8) == "undecidable"        # within margin
    assert classify_outcome(None, 5) == "undecidable"     # run failure


def test_update_confidence():
    assert update_confidence("high", "verified")[0] == "execution_verified"
    assert update_confidence("high", "contradicted")[0] == "rejected"
    assert update_confidence("medium", "undecidable") == ("medium",
        "undecidable: signals inseparable (pos~=neg) or run failure")
    assert update_confidence("low", "unsupported")[0] == "low"
    assert "no assembler template" in update_confidence("low", "unsupported")[1]


def test_rerank_orders_by_final_tier():
    view = [{"final_confidence": "low"}, {"final_confidence": "execution_verified"},
            {"final_confidence": "rejected"}, {"final_confidence": "high"}]
    order = [r["final_confidence"] for r in rerank(view)]
    assert order == ["execution_verified", "high", "low", "rejected"]


def test_rerank_tiebreak_by_candidate_id():
    view = [{"final_confidence": "high", "candidate_id": "zeta"},
            {"final_confidence": "high", "candidate_id": "alpha"},
            {"final_confidence": "execution_verified", "candidate_id": "mid"}]
    out = rerank(view)
    assert [r["candidate_id"] for r in out] == ["mid", "alpha", "zeta"]


def test_classify_execution_records_failure_reason():
    assert classify_execution(None, None) == ("execution_failed", "executor_failure")
    assert classify_execution(8, 8) == (
        "undecidable",
        "positive_negative_no_difference",
    )
    assert classify_execution(19, 0) == ("verified", "target_reached")


def test_rerank_uses_feedback_score_after_confidence_tier():
    view = [
        {"final_confidence": "high", "feedback_score": 1, "candidate_id": "low-score"},
        {"final_confidence": "high", "feedback_score": 3, "candidate_id": "high-score"},
    ]
    assert rerank(view)[0]["candidate_id"] == "high-score"

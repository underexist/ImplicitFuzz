"""Confidence-feedback update rule. KCOV is an execution proxy, so a demotion is
'contradicted' (opposite-direction evidence), never 'falsified'; pos~=neg is
'undecidable' (no demotion). unsupported = no template (not executed)."""

from __future__ import annotations

TIER_ORDER = ["rejected", "low", "medium", "high", "execution_verified"]
OUTCOME_SCORE = {
    "verified": 3,
    "undecidable": 1,
    "execution_failed": 0,
    "unsupported": 0,
    "contradicted": -1,
}


def classify_outcome(signal_pos, signal_neg, margin: int = 2) -> str:
    if signal_pos is None or signal_neg is None:
        return "undecidable"
    if signal_pos - signal_neg >= margin:
        return "verified"
    if signal_neg - signal_pos >= margin:
        return "contradicted"
    return "undecidable"


def classify_execution(signal_pos, signal_neg, margin: int = 2) -> tuple[str, str]:
    """Return an execution status and a reason usable by candidate reranking."""
    if signal_pos is None or signal_neg is None:
        return "execution_failed", "executor_failure"
    if signal_pos - signal_neg >= margin:
        return "verified", "target_reached"
    if signal_neg - signal_pos >= margin:
        return "contradicted", "opposite_direction_signal"
    return "undecidable", "positive_negative_no_difference"


def feedback_score(outcome: str) -> int:
    return OUTCOME_SCORE.get(outcome, 0)


def update_confidence(static_tier: str, outcome: str) -> tuple[str, str]:
    if outcome == "verified":
        return "execution_verified", "execution verified: claimed-satisfy covers deeper than claimed-violate"
    if outcome == "contradicted":
        return "rejected", "contradicted: opposite-direction execution evidence"
    if outcome == "unsupported":
        return static_tier, "unsupported: no assembler template for gate_family"
    if outcome == "execution_failed":
        return static_tier, "execution failed: executor_failure"
    return static_tier, "undecidable: signals inseparable (pos~=neg) or run failure"


def rerank(view: list[dict]) -> list[dict]:
    # primary: final tier descending; secondary: candidate_id ascending (deterministic)
    return sorted(
        view,
        key=lambda r: (
            -TIER_ORDER.index(r["final_confidence"]),
            -r.get("feedback_score", 0),
            r.get("candidate_id", ""),
        ),
    )

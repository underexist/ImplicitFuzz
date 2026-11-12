"""Confidence-feedback loop orchestrator. For each candidate: assemble pos/neg
progs, execute (injected executor), classify the outcome, update the discrete
tier, and build a calibrated view WITHOUT mutating the original candidate."""

from __future__ import annotations

from implicitfuzz.feedback.assemble import assemble_progs
from implicitfuzz.feedback.preflight import validate_assembled_pair, validate_seed_plan
from implicitfuzz.feedback.seed_planner import SeedPlanError, build_seed_plan
from implicitfuzz.feedback.update import (
    classify_execution,
    feedback_score,
    update_confidence,
    rerank,
)


def run_loop(candidates: list[dict], executor, kernel_build_identity: str) -> list[dict]:
    view = []
    for c in candidates:
        asm = assemble_progs(c)
        if asm is None:
            outcome, failure_reason = "unsupported", "unsupported_template"
            sp, sn, tf, tv = None, None, None, None
        else:
            sp, sn = executor(asm["pos"], asm["neg"], c.get("signal_function"))
            outcome, failure_reason = classify_execution(sp, sn)
            tf, tv = asm["template_family"], asm["template_version"]
        final, reason = update_confidence(c["static_confidence"], outcome)
        view.append({
            "candidate_id": c["candidate_id"],
            "candidate_origin": c.get("candidate_origin", "replayed"),
            "static_confidence": c["static_confidence"],
            "execution_status": outcome,
            "final_confidence": final,
            "template_family": tf,
            "template_version": tv,
            "kernel_build_identity": kernel_build_identity,
            "signal_function": c.get("signal_function"),
            "pos_coverage": sp,
            "neg_coverage": sn,
            "reason": reason,
            "failure_reason": failure_reason,
            "feedback_score": feedback_score(outcome),
        })
    return rerank(view)


def run_fact_loop(candidates, evidence_conn, executor, kernel_build_identity: str) -> list[dict]:
    """Run the feedback loop from SQLite-backed candidates.

    Planning and preflight failures are recorded as ``unplanned`` or
    ``preflight_rejected`` and never reach the executor.  This keeps evidence
    failures distinct from semantic execution contradictions.
    """
    view = []
    for candidate in candidates:
        static = candidate.get("static_confidence", "high")
        base = {
            "candidate_id": candidate.get("candidate_id"),
            "candidate_origin": candidate.get("candidate_origin", "fact_planned"),
            "static_confidence": static,
            "kernel_build_identity": kernel_build_identity,
            "signal_function": candidate.get("signal_function"),
            "pos_coverage": None,
            "neg_coverage": None,
            "evidence_refs": {},
            "template_family": candidate.get("gate_family"),
            "template_version": None,
        }
        try:
            plan = build_seed_plan(evidence_conn, candidate)
        except SeedPlanError as exc:
            final, _ = update_confidence(static, "unsupported")
            base.update(
                execution_status="unplanned",
                final_confidence=final,
                reason=f"unplanned: {exc}",
            )
            view.append(base)
            continue

        plan_check = validate_seed_plan(plan)
        if not plan_check["passed"]:
            final, _ = update_confidence(static, "unsupported")
            base.update(
                execution_status="preflight_rejected",
                final_confidence=final,
                reason="preflight rejected: " + ",".join(plan_check["failed"]),
                evidence_refs=plan.evidence_refs,
            )
            view.append(base)
            continue

        assembled = assemble_progs(plan)
        pair_check = validate_assembled_pair(assembled or {})
        if not pair_check["passed"]:
            final, _ = update_confidence(static, "unsupported")
            base.update(
                execution_status="preflight_rejected",
                final_confidence=final,
                reason="preflight rejected: " + pair_check["reason"],
                evidence_refs=plan.evidence_refs,
            )
            view.append(base)
            continue

        pos, neg = executor(assembled["pos"], assembled["neg"], plan.signal_function)
        outcome, failure_reason = classify_execution(pos, neg)
        final, reason = update_confidence(static, outcome)
        base.update(
            execution_status=outcome,
            final_confidence=final,
            reason=reason,
            pos_coverage=pos,
            neg_coverage=neg,
            evidence_refs=plan.evidence_refs,
            template_family=plan.template_family,
            template_version=assembled["template_version"],
            target_field=plan.target_field,
            perturbation=plan.perturbation,
            failure_reason=failure_reason,
            feedback_score=feedback_score(outcome),
        )
        view.append(base)
    return rerank(view)

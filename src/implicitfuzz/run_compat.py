"""Shared safeguards for experiment reuse and completion status."""

from __future__ import annotations

from pathlib import Path

from .util import iso, read_json, read_jsonl, write_json


def _task_id(arm: str, target_id: str, rep: int) -> str:
    return f"{arm}__{target_id}__rep{rep}"


class IncompatibleRunError(RuntimeError):
    """Cached experiment artifacts were produced under a different setup (e.g. LLM model)."""


def configured_model(cfg) -> str:
    return cfg.llm.model


def refuse_model_mismatch(current: str, recorded: str | None, what: str) -> None:
    if recorded is None or recorded == "":
        raise IncompatibleRunError(
            f"refusing to reuse {what}: no llm_model was recorded. Use a fresh out_dir."
        )
    if recorded != current:
        raise IncompatibleRunError(
            f"refusing to reuse {what}: recorded llm_model={recorded!r}, current is {current!r}. "
            "Use a fresh out_dir."
        )


def ensure_out_dir_compatible(out: Path, cfg) -> None:
    """Refuse to resume a run directory whose snapshot or artifacts used another model."""
    current = configured_model(cfg)
    out = Path(out)
    snap_path = out / "config_snapshot.json"
    if snap_path.exists():
        old = read_json(snap_path)
        refuse_model_mismatch(current, old.get("llm_model"), str(snap_path))
    extraction_dir = out / "extraction"
    if extraction_dir.is_dir():
        for p in sorted(extraction_dir.glob("*.json")):
            rec = read_json(p)
            refuse_model_mismatch(current, rec.get("llm_model"), f"extraction {p}")
    results_dir = out / "results"
    if results_dir.is_dir():
        for p in sorted(results_dir.glob("*.json")):
            rec = read_json(p)
            recorded = rec.get("llm_model")
            if recorded:
                refuse_model_mismatch(current, recorded, f"result {p}")
            elif not snap_path.exists():
                refuse_model_mismatch(current, None, f"result {p}")


def write_config_snapshot(out: Path, cfg, targets, arms, reps) -> None:
    out = Path(out)
    ensure_out_dir_compatible(out, cfg)
    path = out / "config_snapshot.json"
    payload = {
        "config_path": getattr(cfg, "path", ""),
        "started": iso(),
        "targets": [t.id for t in targets],
        "arms": list(arms),
        "reps": reps,
        "llm_model": configured_model(cfg),
        "budget": cfg.budget.__dict__,
    }
    if path.exists():
        old = read_json(path)
        payload["started"] = old.get("started", payload["started"])
        payload["resumed"] = iso()
    write_json(path, payload)


def arm_completion_errors(out: Path, targets, arms, reps) -> list[str]:
    """Generic completion failures: crashed/skipped tasks or a missing (target, rep) record."""
    out = Path(out)
    errors: list[str] = []
    status_path = out / "status.jsonl"
    if status_path.exists():
        for rec in read_jsonl(status_path):
            ev = rec.get("ev")
            if ev in ("task_crash", "skip_no_extraction"):
                errors.append(
                    f"{ev}: arm={rec.get('arm')} target={rec.get('target')} rep={rec.get('rep')}"
                )
    for arm in arms:
        for t in targets:
            tid = t.id if hasattr(t, "id") else t
            for rep in range(reps):
                p = out / "results" / f"{_task_id(arm, tid, rep)}.json"
                if not p.exists():
                    errors.append(f"missing record: arm={arm} target={tid} rep={rep}")
    return errors


def seedgen_completion_errors(results: list[dict], targets, reps) -> list[str]:
    have = {(r.get("target"), r.get("rep")) for r in results}
    errors: list[str] = []
    rep_list = list(reps)
    for t in targets:
        tid = t.id if hasattr(t, "id") else t
        for rep in rep_list:
            if (tid, rep) not in have:
                errors.append(f"missing record: arm=seedgen target={tid} rep={rep}")
    return errors


def seedgen_pre_model_failure(rec: dict) -> bool:
    """True when SeedGen failed before any model call (no tokens, empty seed)."""
    if rec.get("evaluable") is False:
        return True
    if rec.get("evaluable") is True:
        return False
    tokens = rec.get("tokens") or 0
    seed = rec.get("final_program") or rec.get("seed_syz") or ""
    failed = bool(rec.get("error")) or rec.get("state") == "error"
    return bool(failed) and not tokens and not seed


def record_evaluable(rec: dict) -> bool:
    """Whether infrastructure was sufficient to evaluate the method.

    A model that ran and exhausted budget with no seed is evaluable (method
    failure). A failure before the model ran, or a guest that never produced
    call records for a program that should have them, is not.
    """
    if rec.get("evaluable") is False:
        return False
    if rec.get("evaluable") is True:
        return True
    arm = rec.get("arm")
    if arm == "seedgen" or "seed_syz" in rec or rec.get("state") in ("error", "success", "giveup"):
        return not seedgen_pre_model_failure(rec)
    execs = rec.get("executions") or []
    if any((e.get("oracle") or {}).get("executed") for e in execs):
        return True
    online = rec.get("final_online") or {}
    if online.get("executed"):
        return True
    if execs or rec.get("n_executions"):
        return False
    return True


def run_has_execution_evidence(run: dict) -> bool:
    """True when a reverify (or online) run produced evidence that the program executed."""
    if not run:
        return False
    if run.get("executed"):
        return True
    if run.get("vm_error"):
        return False
    if run.get("calls"):
        return True
    return False


def reverify_runs_evaluable(runs) -> bool:
    """True if at least one reverify run has execution evidence."""
    return any(run_has_execution_evidence(r) for r in (runs or []))


def method_counts(planned: int, evaluable: int, success: int) -> dict:
    """Shared planned / evaluable / success fields for both report paths.

    The success rate is defined only over evaluable tasks. An empty evaluable
    set yields None, not 0.0, so an unevaluated failure is not reported as
    0% method success.
    """
    rate = (success / evaluable) if evaluable else None
    return {
        "planned": planned,
        "evaluable": evaluable,
        "success": success,
        "confirmed_rate": rate,
        "valid_seed_rate": rate,
    }

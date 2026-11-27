"""Upstream syzkaller SeedGen (`syz-aflow -workflow seed-gen-file-line`) as the external baseline.

Important: aflow caches LLM replies by request hash inside <workdir>/cache/llm.
Repetitions sharing one workdir would replay identical trajectories, so every
repetition gets its own workdir whose cache/ symlinks all non-LLM entry types
(kernel checkout/build, etc.) to an existing shared workdir.
"""

from __future__ import annotations

import json
import os
import shutil
import shlex
import signal
import subprocess
import time
from pathlib import Path

from .run_compat import seedgen_completion_errors, seedgen_pre_model_failure
from .targets import filter_targets, load_targets
from .util import ensure_dir, iso, read_json, write_json

WORKFLOW = "seed-gen-file-line"


def _selected_targets(cfg, only_targets=None):
    return filter_targets(load_targets(cfg.experiment.targets), only_targets)


def _selected_reps(cfg, only_reps=None):
    if only_reps is not None:
        return list(only_reps)
    return list(range(cfg.experiment.reps))



def seedgen_dir(cfg) -> Path:
    return cfg.out / "seedgen"


def prepare(cfg, only_targets=None, only_reps=None) -> None:
    sg = cfg.seedgen
    if not sg.base_input or not Path(sg.base_input).exists():
        raise SystemExit("seedgen.base_input must point to a JSON with KernelRepo/KernelCommit/KernelConfig/"
                         "Image/Type/VM/Syzkaller/TargetOS/TargetArch (the inputs you already use for syz-aflow)")
    base = json.loads(Path(sg.base_input).read_text())
    base_dir = Path(sg.base_input).resolve().parent
    for k, v in list(base.items()):  # resolve @relative paths against the base file location
        if isinstance(v, str) and v.startswith("@") and not v.startswith("@@"):
            p = Path(v[1:])
            if not p.is_absolute():
                base[k] = "@" + str((base_dir / p).resolve())
    targets = _selected_targets(cfg, only_targets)
    reps = _selected_reps(cfg, only_reps)
    root = ensure_dir(seedgen_dir(cfg))
    shared_cache = Path(sg.shared_workdir) / "cache" if sg.shared_workdir else None
    for rep in reps:
        tdir = ensure_dir(root / f"rep{rep}" / "tasks")
        expected = {f"{t.id}.json" for t in targets}
        extra = sorted(p.name for p in tdir.glob("*.json") if p.name not in expected)
        if extra:
            raise SystemExit(
                f"seedgen tasks dir {tdir} has unexpected files {extra}; "
                f"use a fresh out_dir or remove them so only {sorted(expected)} remain"
            )
        wd = ensure_dir(root / f"rep{rep}" / "workdir")
        for t in targets:
            task = dict(base)
            task.update({"FilePath": t.file, "LineNumber": t.line, "AgentName": f"ifz-{t.id}-rep{rep}"})
            write_json(tdir / f"{t.id}.json", task)
        cache = ensure_dir(wd / "cache")
        if shared_cache and shared_cache.exists():
            for entry in shared_cache.iterdir():
                if entry.name in ("llm", "tmp") or not entry.is_dir():
                    continue
                link = cache / entry.name
                if not link.exists():
                    os.symlink(entry.resolve(), link)
        elif rep != (reps[0] if reps else 0):
            print(f"note: no seedgen.shared_workdir; rep{rep} will share rep0's kernel build when it starts")
    print(f"prepared {len(targets)} targets x {len(reps)} reps under {root}")


def link_shared_cache(src: Path, dst: Path) -> None:
    """Symlink every non-LLM cache entry type (kernel checkout/build, ...) from src into dst."""
    if not src.exists():
        return
    dst.mkdir(parents=True, exist_ok=True)
    for entry in src.iterdir():
        if entry.name in ("llm", "tmp") or not entry.is_dir():
            continue
        link = dst / entry.name
        if not link.exists():
            os.symlink(entry.resolve(), link)
            print(f"[seedgen] {dst.parent.parent.name}: sharing cache/{entry.name} from {src.parent.parent.name}")


def _cmd(cfg, rep: int, input_dir=None) -> list[str]:
    sg = cfg.seedgen
    root = seedgen_dir(cfg) / f"rep{rep}"
    cmd = [sg.syz_aflow, "-workflow", WORKFLOW, "-provider", sg.provider, "-input", str(input_dir or (root / "tasks")), "-workdir", str(root / "workdir"),
           "-parallel", str(sg.parallel), "-token-limit", str(sg.token_limit or cfg.budget.tokens_per_task),
           "-model", sg.model or cfg.llm.model, *sg.extra_args]
    if sg.syz_env:
        cmd = [sg.syz_env] + cmd
    return cmd


def run(cfg, hours: float | None = None, reps: list[int] | None = None, only_targets=None) -> int:
    deadline = time.time() + hours * 3600 if hours else None
    root = seedgen_dir(cfg)
    worst = 0
    for rep in _selected_reps(cfg, reps):
        if deadline and time.time() >= deadline:
            print("[seedgen] deadline reached, not starting further reps")
            worst = worst or 1
            break
        if rep > 0 and not cfg.seedgen.shared_workdir:
            link_shared_cache(root / "rep0" / "workdir" / "cache", root / f"rep{rep}" / "workdir" / "cache")
        tasks = root / f"rep{rep}" / "tasks"
        input_dir = tasks
        if only_targets is not None:
            wanted = {t.id for t in _selected_targets(cfg, only_targets)}
            staged = root / f"rep{rep}" / "tasks-selected"
            if staged.exists():
                shutil.rmtree(staged)
            staged.mkdir(parents=True)
            present = {p.stem for p in tasks.glob("*.json")}
            missing = sorted(wanted - present)
            if missing:
                print(f"[seedgen] run --targets missing prepared tasks: {missing}")
                worst = worst or 2
                continue
            for p in tasks.glob("*.json"):
                if p.stem in wanted:
                    shutil.copy2(p, staged / p.name)
            input_dir = staged
        cmd = _cmd(cfg, rep, input_dir)
        log = root / f"rep{rep}" / "syz-aflow.log"
        print(f"[{iso()}] seedgen rep{rep}: {' '.join(shlex.quote(c) for c in cmd)}\n  log: {log}")
        env = {**os.environ, **{k: str(v) for k, v in cfg.seedgen.env.items()}}
        if cfg.seedgen.provider == "openai":
            # Existing process-environment credentials win over llm: (setdefault).
            base_from_env = "OPENAI_BASE_URL" in os.environ or "OPENAI_BASE_URL" in cfg.seedgen.env
            key_from_env = "OPENAI_API_KEY" in os.environ or "OPENAI_API_KEY" in cfg.seedgen.env
            env.setdefault("OPENAI_BASE_URL", cfg.llm.base_url)
            if cfg.api_key() and not env.get("OPENAI_API_KEY"):
                env["OPENAI_API_KEY"] = cfg.api_key()
            model = cfg.seedgen.model or cfg.llm.model
            print(f"[seedgen] provider=openai model={model} endpoint={env.get('OPENAI_BASE_URL')} "
                  f"endpoint_source={'env/seedgen.env' if base_from_env else 'llm.base_url'} "
                  f"key_source={'env/seedgen.env' if key_from_env else 'llm.api_key_env'}")
        with open(log, "a") as lf:
            p = subprocess.Popen(cmd, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True, env=env)
            try:
                while p.poll() is None:
                    if deadline and time.time() >= deadline:
                        print("[seedgen] deadline: sending SIGINT (aborted tasks resume on restart)")
                        os.killpg(p.pid, signal.SIGINT)
                        p.wait(timeout=600)
                        break
                    time.sleep(10)
            except KeyboardInterrupt:
                os.killpg(p.pid, signal.SIGINT)
                p.wait(timeout=600)
                raise
        print(f"[{iso()}] seedgen rep{rep} exited rc={p.returncode}")
        if p.returncode:
            worst = p.returncode if p.returncode > 0 else 1
    return worst


def _trajectory_spans(html_path: Path) -> list[dict]:
    """Recover span JSON embedded in the trajectory HTML (`const rawData = [...]`)."""
    if not html_path.exists():
        return []
    text = html_path.read_text(errors="replace")
    i = text.find("const rawData = ")
    if i < 0:
        return []
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[i + len("const rawData = "):])
        return obj if isinstance(obj, list) else []
    except json.JSONDecodeError:
        return []


def collect(cfg, only_targets=None, only_reps=None) -> list[dict]:
    selected = _selected_targets(cfg, only_targets)
    targets = {t.id for t in selected}
    reps = _selected_reps(cfg, only_reps)
    root = seedgen_dir(cfg)
    results = []
    for rep in reps:
        traj = root / f"rep{rep}" / "workdir" / "trajectories"
        for state in ("success", "giveup", "error"):
            for p in sorted((traj / state).glob("*.json")) if (traj / state).exists() else []:
                r = read_json(p)
                tid = r.get("id") or p.stem
                if tid not in targets:
                    continue
                o = r.get("outputs") or {}
                spans = _trajectory_spans(p.with_suffix(".html"))
                tokens = sum((s.get("InputTokens") or 0) + (s.get("OutputTokens") or 0)
                             + (s.get("OutputThoughtsTokens") or 0) for s in spans if s.get("Type") == "llm")
                analyzer = [s.get("Reply") or s.get("Results") or "" for s in spans
                            if s.get("Name") == "reachability-analyzer" and s.get("Type") in ("agent", "tool")]
                rec = {
                    "task": f"seedgen__{tid}__rep{rep}", "arm": "seedgen", "target": tid, "rep": rep,
                    "state": r.get("state", state), "seed_syz": o.get("SeedSyz", ""),
                    "pc_success": bool(o.get("Success")), "give_up": bool(o.get("GiveUp")),
                    "reason": o.get("Reason", ""), "error": r.get("error", ""),
                    "duration_s": (r.get("duration_ms") or 0) / 1000, "tokens": tokens,
                    "analyzer_handoffs": [a for a in analyzer if a],
                    "n_code_fixer_calls": sum(1 for s in spans if s.get("Name") == "code-fixer"
                                              and s.get("Type") == "tool"),
                }
                rec["evaluable"] = not seedgen_pre_model_failure(rec)
                if not rec["evaluable"]:
                    rec["infra_fault"] = rec.get("error") or "failure before any model call"
                results.append(rec)
    this_round = results
    errors = seedgen_completion_errors(this_round, selected, reps)
    dest = root / "results.json"
    selected_keys = {(t.id, rep) for t in selected for rep in reps}
    if dest.exists() and (only_targets is not None or only_reps is not None):
        prev = read_json(dest)
        if not isinstance(prev, list):
            prev = []
        # Keep historical rows for other targets/reps only. Completeness is
        # decided from this round's trajectories, not from a leftover row.
        kept = [row for row in prev if (row.get("target"), row.get("rep")) not in selected_keys]
        merged = kept + this_round
    else:
        merged = this_round
    write_json(dest, merged)
    print(f"collected {len(this_round)} seedgen results this round ({len(merged)} in {dest})")
    for e in errors:
        print(f"[seedgen] incomplete: {e}")
    return this_round

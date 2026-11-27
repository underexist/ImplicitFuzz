"""LLM judges for constraint omission (post-hoc, arm-symmetric).

Per (target, rep):
  A = constraints of the ST handoff (structured, already atomic)
  B = atomic constraints stated in the FT handoff (LLM atomizer)
  R = de-duplicated union of A and B  -> reference set (built symmetrically from both arms)
Then each arm's handoff (ST JSON, FT text, and SeedGen's analyzer replies for the
same target/rep) is matched against R: full / partial / absent.
Execution level: each arm's final seed's re-verification record is judged against R.
Every judge call is cached on disk (re-running is free) and exportable for human audit.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .. import prompts
from ..util import extract_json_block, read_json, write_json


class CachedJudge:
    def __init__(self, llm, cache_dir: Path):
        self.llm = llm
        self.cache_dir = cache_dir

    def ask(self, prompt: str, max_tokens: int = 8192) -> dict:
        key = hashlib.sha256((self.llm.model + "\n" + prompt).encode()).hexdigest()[:24]
        p = self.cache_dir / f"{key}.json"
        if p.exists():
            return read_json(p)["answer"]
        msgs = [{"role": "system", "content": "You are a meticulous evaluator. Reply with JSON only."},
                {"role": "user", "content": prompt}]
        last = None
        for _ in range(3):
            r = self.llm.chat(msgs, None, max_tokens=max_tokens)
            try:
                ans = extract_json_block(r.content)
                write_json(p, {"prompt": prompt, "answer": ans, "model": self.llm.model})
                return ans
            except ValueError as e:
                last = e
                msgs += [r.raw_message, {"role": "user", "content": "Reply with valid JSON only."}]
        raise RuntimeError(f"judge failed to return JSON: {last}")


def _fmt_list(items: list[dict], prefix: str) -> str:
    return "\n".join(f"{prefix}{i + 1}: {it}" for i, it in enumerate(items))


def st_items(ex: dict) -> list[str]:
    h = ex["st"].get("handoff")
    if not h:
        return []
    out = []
    for c in h["constraints"]:
        when = c["when"] if isinstance(c["when"], str) else json.dumps(c["when"])
        out.append(f"[{c['category']}] {c['object']} {c['field']} {c['relation']} {c['value']} "
                   f"when: {when}; how: {c['how_to_satisfy']}")
    return out


def build_reference(judge: CachedJudge, ex: dict) -> dict:
    a = st_items(ex)
    if not a:  # invalid ST JSON -> atomize its raw text like the FT note
        a = [c["text"] for c in judge.ask(prompts.JUDGE_ATOMIZE.format(note=ex["st"]["text"]))["constraints"]]
    b_obj = judge.ask(prompts.JUDGE_ATOMIZE.format(note=ex["ft"]["text"]))
    b = [c["text"] for c in b_obj.get("constraints", [])]
    ref = judge.ask(prompts.JUDGE_DEDUP.format(a=_fmt_list(a, "A"), b=_fmt_list(b, "B")))
    items = ref.get("reference", [])
    for i, it in enumerate(items):
        it["id"] = f"R{i + 1}"
    return {"A": a, "B": b, "B_detail": b_obj.get("constraints", []), "reference": items}


def match_handoff(judge: CachedJudge, reference: list[dict], handoff_text: str) -> dict[str, dict]:
    if not handoff_text.strip():
        return {r["id"]: {"status": "absent", "missing": "empty handoff", "quote": ""} for r in reference}
    ref_txt = "\n".join(f"{r['id']} [{r.get('category', '')}]: {r['text']}" for r in reference)
    ans = judge.ask(prompts.JUDGE_MATCH.format(reference=ref_txt, handoff=handoff_text))
    got = {it.get("id"): it for it in ans.get("items", [])}
    return {r["id"]: got.get(r["id"], {"status": "absent", "missing": "not judged", "quote": ""})
            for r in reference}


def judge_execution(judge: CachedJudge, reference: list[dict], program: str, record: str) -> dict[str, dict]:
    ref_txt = "\n".join(f"{r['id']} [{r.get('category', '')}]: {r['text']}" for r in reference)
    ans = judge.ask(prompts.JUDGE_EXEC.format(reference=ref_txt, program=program or "(none)",
                                              record=record or "(no record)"))
    got = {it.get("id"): it for it in ans.get("items", [])}
    return {r["id"]: got.get(r["id"], {"status": "unknown", "evidence": ""}) for r in reference}


def run_omission_analysis(cfg, llm) -> list[dict]:
    out = cfg.out
    judge = CachedJudge(llm, out / "analysis" / "judge_cache")
    seedgen = {}
    sgp = out / "seedgen" / "results.json"
    if sgp.exists():
        for r in read_json(sgp):
            seedgen[(r["target"], r["rep"])] = r
    rows = []
    for exp in sorted((out / "extraction").glob("*.json")):
        ex = read_json(exp)
        key = (ex["target"], ex["rep"])
        ref = build_reference(judge, ex)
        R = ref["reference"]
        handoffs = {"st": ex["st"]["text"], "ft": ex["ft"]["text"]}
        if key in seedgen:
            handoffs["seedgen"] = "\n\n---\n\n".join(seedgen[key].get("analyzer_handoffs") or [])
        matches = {arm: match_handoff(judge, R, txt) for arm, txt in handoffs.items()}
        exec_level = {}
        for arm in handoffs:
            task = f"{arm}__{ex['target']}__rep{ex['rep']}"
            rv = out / "reverify" / f"{task}.json"
            if rv.exists():
                rvd = read_json(rv)
                prog = _final_program(out, arm, task, seedgen.get(key))
                exec_level[arm] = judge_execution(judge, R, prog, rvd.get("record", ""))
        row = {"target": ex["target"], "rep": ex["rep"], "reference": R, "A": ref["A"], "B": ref["B"],
               "match": matches, "exec": exec_level,
               "handoff_chars": {a: len(t) for a, t in handoffs.items()}}
        rows.append(row)
        write_json(out / "analysis" / "omission" / f"{ex['target']}__rep{ex['rep']}.json", row)
        print(f"omission {ex['target']} rep{ex['rep']}: |R|={len(R)} " + " ".join(
            f"{a}:absent={sum(v['status'] == 'absent' for v in m.values())}" for a, m in matches.items()))
    return rows


def _final_program(out: Path, arm: str, task: str, sg: dict | None) -> str:
    if arm == "seedgen":
        return (sg or {}).get("seed_syz", "")
    p = out / "results" / f"{task}.json"
    return read_json(p).get("final_program", "") if p.exists() else ""


def export_audit_csv(cfg, n_per_arm: int = 40) -> Path:
    """Sample judge decisions for a human audit (fill the 'human' column, then `ifz analyze --audit`)."""
    import csv
    import random
    out = cfg.out
    rows = []
    for p in sorted((out / "analysis" / "omission").glob("*.json")):
        row = read_json(p)
        refs = {r["id"]: r for r in row["reference"]}
        for arm, m in row["match"].items():
            for rid, v in m.items():
                rows.append({"target": row["target"], "rep": row["rep"], "arm": arm, "rid": rid,
                             "reference": refs[rid]["text"], "judge": v.get("status"), "quote": v.get("quote", ""),
                             "human": ""})
    rnd = random.Random(1)
    sample = []
    for arm in sorted({r["arm"] for r in rows}):
        pool = [r for r in rows if r["arm"] == arm]
        sample += rnd.sample(pool, min(n_per_arm, len(pool)))
    path = out / "analysis" / "audit_sample.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(sample[0].keys()) if sample else ["empty"])
        w.writeheader()
        w.writerows(sample)
    return path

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


def content_chars(arm: str, text: str, ex: dict | None = None) -> int:
    """Characters of *content* (JSON keys and punctuation excluded for ST), for length control."""
    if arm == "st" and ex and ex["st"].get("handoff"):
        def walk(v):
            if isinstance(v, str):
                return len(v)
            if isinstance(v, dict):
                return sum(walk(x) for x in v.values())
            if isinstance(v, list):
                return sum(walk(x) for x in v)
            return len(str(v))
        return walk(ex["st"]["handoff"])
    return len(text or "")


def load_gold(cfg, target_id: str) -> list[dict] | None:
    """Optional human-written ground-truth constraints: targets/gold/<target>.yaml (calibration subset)."""
    import yaml
    p = Path(cfg.experiment.targets).parent / "gold" / f"{target_id}.yaml"
    if not p.exists():
        return None
    items = (yaml.safe_load(p.read_text()) or {}).get("constraints") or []
    return [{"id": f"G{i + 1}", "text": it["text"] if isinstance(it, dict) else str(it),
             "category": it.get("category", "") if isinstance(it, dict) else ""} for i, it in enumerate(items)]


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
               "handoff_chars": {a: len(t) for a, t in handoffs.items()},
               "content_chars": {a: content_chars(a, t, ex) for a, t in handoffs.items()}}
        gold = load_gold(cfg, ex["target"])
        if gold:
            row["gold"] = gold
            row["gold_match"] = {arm: match_handoff(judge, gold, txt) for arm, txt in handoffs.items()}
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


def _handoff_file(out: Path, arm: str, target: str, rep: int) -> str:
    if arm == "seedgen":
        return str(out / "seedgen" / "results.json") + f" ({target}, rep{rep}: analyzer_handoffs)"
    return str(out / "extraction" / f"{target}__rep{rep}.json") + f" ({arm}.text)"


def score_audit(path: str) -> dict:
    """Agreement between the LLM judge and the human labels in a filled audit CSV."""
    import csv
    labels = ("full", "partial", "absent")
    pairs = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            h, j = (r.get("human") or "").strip().lower(), (r.get("judge") or "").strip().lower()
            if h in labels and j in labels:
                pairs.append((j, h, r.get("arm", "")))

    def kappa(ps, cats):
        n = len(ps)
        if n == 0:
            return float("nan"), float("nan")
        po = sum(a == b for a, b in ps) / n
        pe = sum((sum(a == c for a, _ in ps) / n) * (sum(b == c for _, b in ps) / n) for c in cats)
        return po, (po - pe) / (1 - pe) if pe < 1 else 1.0
    three = [(a, b) for a, b, _ in pairs]
    binary = [("absent" if a == "absent" else "present", "absent" if b == "absent" else "present") for a, b, _ in pairs]
    po3, k3 = kappa(three, labels)
    po2, k2 = kappa(binary, ("absent", "present"))
    res = {"n": len(pairs), "agreement_3way": po3, "kappa_3way": k3, "agreement_absent_vs_present": po2,
           "kappa_absent_vs_present": k2, "per_arm": {}}
    for arm in sorted({a for _, _, a in pairs}):
        ps = [("absent" if a == "absent" else "present", "absent" if b == "absent" else "present")
              for a, b, x in pairs if x == arm]
        po, k = kappa(ps, ("absent", "present"))
        res["per_arm"][arm] = {"n": len(ps), "agreement": po, "kappa": k}
    return res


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
                             "handoff_file": _handoff_file(out, arm, row["target"], row["rep"]), "human": ""})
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

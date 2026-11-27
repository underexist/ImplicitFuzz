"""Evidence checks and paired tables for the registered handoff comparison."""
from hashlib import sha256
from pathlib import Path

from .stats import cluster_bootstrap_ci, mcnemar_exact


class ArchiveCitations:
    """Resolve reviewer-supplied pointers against the original archived text."""
    def __init__(self, out):
        self.root = Path(out).resolve()
        self.files = {}

    def verified(self, ref):
        if not isinstance(ref, dict) or not isinstance(ref.get("file"), str):
            return False
        name = Path(ref["file"])
        path = (self.root / name).resolve()
        if name.is_absolute() or not path.is_relative_to(self.root) or not path.is_file():
            return False
        if path not in self.files:
            data = path.read_bytes()
            self.files[path] = sha256(data).hexdigest(), data.decode("utf-8").splitlines()
        digest, lines = self.files[path]
        line, quote = ref.get("line"), ref.get("quote")
        return (digest == ref.get("sha256") and type(line) is int and 1 <= line <= len(lines)
                and isinstance(quote, str) and bool(quote.strip()) and quote in lines[line - 1])


def paired_table(outcomes):
    """Paired FT/ST method outcomes. Infrastructure faults are omitted."""
    groups = {arm: {(t, n): s for (a, t, n), s in outcomes.items()
                    if a == arm and s not in ("infra_fault", "reverify_unevaluable")}
              for arm in ("ft", "st")}
    ft, st = groups["ft"], groups["st"]
    pairs = ft.keys() & st.keys()
    cells = dict.fromkeys(("both", "st_only", "ft_only", "neither"), 0)
    differences = {}
    for key in sorted(pairs):
        differences.setdefault(key[0], []).append(int(st[key] == "valid") - int(ft[key] == "valid"))
        cell = {(True, True): "both", (True, False): "st_only",
                (False, True): "ft_only", (False, False): "neither"}[st[key] == "valid", ft[key] == "valid"]
        cells[cell] += 1
    return dict(cells, paired=len(pairs), unmatched_ft=len(ft.keys() - st.keys()),
                unmatched_st=len(st.keys() - ft.keys()),
                st_minus_ft=(cells["st_only"] - cells["ft_only"]) / len(pairs) if pairs else None,
                target_cluster_ci95=cluster_bootstrap_ci(differences) if len(differences) >= 2 else None,
                exact_mcnemar_p=mcnemar_exact(cells["st_only"], cells["ft_only"]) if pairs else None)


def target_tables(outcomes, register):
    groups = {"yes": {}, "no": {}, "uncertain": {}, "unregistered": {}}
    for target, row in register.items():
        if row["pc_implies_state"] not in ("yes", "no", "uncertain") or not row.get("basis", "").strip():
            raise ValueError(f"invalid target annotation: {target}")
    for key, status in outcomes.items():
        group = register.get(key[1], {}).get("pc_implies_state", "unregistered")
        groups[group][key] = status
    return {key: paired_table(rows) for key, rows in groups.items()}


def constraint_kind(row):
    kind = row.get("kind", "undetermined")
    if kind not in ("necessary", "recipe", "undetermined"):
        raise ValueError(f"unknown constraint kind: {kind}")
    if kind != "undetermined" and not row.get("kind_basis", "").strip():
        raise ValueError("classified constraints require a rationale")
    return kind


def repair_material(audited):
    material = {}
    for r in audited:
        if r.get("correct") is True and r["source"] == "documented" and r["ft"] == "absent":
            key = (r["target"], r["rep"], r["constraint"])
            material[key] = constraint_kind(r)
    return material


def intervention_kind(item, material):
    kinds = {material.get((item["target"], item["rep"], r["text"])) for r in item.get("restored", [])}
    if not kinds or None in kinds or "undetermined" in kinds:
        return None
    return next(iter(kinds)) if len(kinds) == 1 else "mixed"

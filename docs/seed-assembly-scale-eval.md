# Seed Assembly Scale Evaluation

**Date:** 2026-08-14

## Evaluation scope

This evaluation measures three separate properties:

1. whether the evidence-backed planner covers the available gate seeds;
2. whether the current two template families can produce preflight-valid pairs;
3. whether those pairs remain directionally stable under repeated real QEMU/KCOV execution.

The evaluation uses the merged multi-TU database:

```text
/tmp/reverse_lookup_smoke.db
```

The database contains 1062 `access_fact`, 505 `branch_fact`, 148 `gate_seed_candidate`, 955 `gate_prior_write_candidate`, 423 `call_fact`, and 35 `alias_fact` rows.

## Static planning results

The batch planner processes every gate seed exactly once:

| Metric | Result |
|---|---:|
| Gate seeds | 148 |
| Renderable | 10 |
| Fixed-file | 5 |
| Fixed-buffer | 5 |
| Preflight passed | 10 |
| Unsupported by current template registry | 138 |

The 138 unsupported cases are retained in the denominator and are not silently dropped. They mostly involve `io_kiocb.flags`, lifecycle/resource internals, or operations without a v1 renderer.

Command:

```bash
python3 scripts/run_batch_seed_eval.py \
  --db /tmp/reverse_lookup_smoke.db \
  --out feedback/eval/batch-seed-eval-2026-08-14.json
```

## Real execution results

The 10 renderable gate seeds were executed twice each. Each differential sample contains one positive and one negative program, so this means:

- 10 distinct gate seeds;
- 20 differential samples;
- 40 complete QEMU/KCOV program executions;
- no execution undecidable or contradicted in the positive candidate set.

| Template family | Gate seeds | Repeats | Differential rows | Signal | Verified |
|---|---:|---:|---:|---|---:|
| `fixed_file` | 5 | 2 | 10 | `io_read: 19 / 0` | 10/10 |
| `fixed_buffer` | 5 | 2 | 10 | `io_prep_rw: 8 / 3` | 10/10 |

Commands:

```bash
python3 execverify/run_batch_feedback.py \
  --db /tmp/reverse_lookup_smoke.db \
  --batch feedback/eval/batch-seed-eval-2026-08-14.json \
  --out feedback/eval/batch-seed-feedback-2026-08-14.json \
  --repeats 2
```

## Directional negative control

The deliberately reversed `ff_mutant` candidate was executed with the existing correct candidate:

| Candidate | Positive / negative signal | Result |
|---|---:|---|
| `ff_real` | 19 / 0 | `execution_verified` |
| `ff_mutant` | 0 / 19 | `rejected` (`contradicted`) |

This demonstrates that the feedback loop can reject an opposite-direction predicate rather than merely reward any executable template.

## Interpretation and limitation

The result is stronger than a single replay because it covers 10 independently identified gate-seed rows and repeats each differential twice. However, the current v1 renderer reuses one program pair per template family:

- `fixed_file`: one program reuse key across 5 gate seeds;
- `fixed_buffer`: one program reuse key across 5 gate seeds.

Therefore the result demonstrates cross-gate evidence planning and execution stability, not five independent syscall-program synthesis mechanisms per family. The next convincing scale step is to make register count, probe operation, and target-specific parameter bindings vary from facts, then measure unique program keys and held-out gate performance.

## Artifacts

- Static batch report: `feedback/eval/batch-seed-eval-2026-08-14.json`
- Real feedback report: `feedback/eval/batch-seed-feedback-2026-08-14.json`
- Negative control report: `feedback/eval/negative-control-2026-08-14.json`

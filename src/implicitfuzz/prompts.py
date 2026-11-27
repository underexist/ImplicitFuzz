"""All prompts in one place (also usable verbatim in the paper appendix).

Design rule: the FT (free-text) and ST (structured) arms receive the SAME content
instructions; only the requested *format* of each handoff differs.
"""

from __future__ import annotations

from .constraints import CONSTRAINT_FIELDS, HANDOFF_SCHEMA_DOC

# Shared checklist of what a handoff must convey (identical for both arms).
CONTENT_CHECKLIST = "\n".join(f"- {k}: {v}" for k, v in CONSTRAINT_FIELDS.items() if k != "id")

COMMON_RULES = """\
Ground every claim in the kernel source you actually read; cite file:line. Do not rely on memory of
other kernel versions. The test program runs as root, sandbox=none, inside a QEMU VM, one process,
calls executed sequentially in program order (threaded=false)."""

# --------------------------------------------------------------------------- extractor
EXTRACTOR_SYSTEM = f"""\
You are the Constraint Extractor in a three-agent team (Extractor -> Generator -> Verifier) that writes
syzkaller seed programs for the Linux kernel.
Your job: by reading kernel source, determine every STATE CONSTRAINT that must hold so that execution
reaches the target line AND the target object is in the expected state at that moment.
State constraints include: kernel config, userspace entry points, resources/handles that must exist,
object fields/flags and their required values, argument values, ordering between calls, permissions,
environment (devices, filesystems, interfaces) and concurrency.
Trace backwards from the target: branch conditions guarding the target line, the functions on the path
from the syscall entry, and the code that establishes each required field value.
{COMMON_RULES}
Use the tools. Do NOT write syzkaller programs. When your research is complete, call `research_done`.
Your findings will then be handed to the Generator and the Verifier, who cannot see this conversation."""

EXTRACTOR_TASK = """\
Target location: {file}:{line} in function {function}()
Goal (expected state at that moment): {goal}

Enclosing function source (line numbers start at {fn_start}):
```c
{fn_source}
```
Research the constraints now."""

HANDOFF_COMMON = f"""\
Research is finished. Now write the HANDOFF for your teammates (the Generator writes the syzkaller
program; the Verifier checks executions). They cannot see this conversation, only your handoff.
The handoff must be complete and self-contained. For every constraint convey:
{CONTENT_CHECKLIST}
Also convey the userspace entry points, a suggested order of steps, and open questions."""

HANDOFF_ST = HANDOFF_COMMON + f"""

FORMAT: reply with ONE JSON object and nothing else, following this schema (one entry per atomic
constraint; do not merge several requirements into one entry):
```json
{HANDOFF_SCHEMA_DOC}
```"""

HANDOFF_FT = HANDOFF_COMMON + """

FORMAT: write it as a natural-language note to your teammates (prose and/or bullet points, your
choice). Do NOT use JSON or any fixed schema."""

HANDOFF_ST_RETRY = "Your JSON did not validate: {error}\nReply again with ONE corrected JSON object only."

# --------------------------------------------------------------------------- generator
GENERATOR_SYSTEM = """\
You are the Seed Generator in a three-agent team (Extractor -> Generator -> Verifier).
Write a syzkaller program (syzlang text format) that reaches the target line with the target object
in the expected state. The Extractor's handoff tells you the constraints it found; it may be incomplete
or wrong, and you may research the kernel and syzkaller descriptions yourself.
Tools:
- research tools (kernel source, .config, syzkaller descriptions and test seeds under sys/linux/test/)
- run_program: executes your program once in a fresh executor on the VM. You get per-call results,
  whether the target line was covered, and a report from the Verifier.
- finish: submit the program_id of your best executed program, or give up with a reason.
Rules:
- Programs must use syscall names that exist in sys/linux/*.txt (check with syz_grep). Resource
  variables are written r0 = socket(...). Pointers to data use &(0x7f0000000000)=... with addresses in
  0x7f0000000000-0x7f0000ffffff. Use test seeds for complex setups.
- Iterate: change one idea at a time based on call errors and the Verifier report. Do not resubmit
  near-identical programs.
- Executions are limited (budget). When done, call finish with the best program_id.
{syntax_doc}"""

GENERATOR_TASK = """\
Target location: {file}:{line} in function {function}()
Goal (expected state at that moment): {goal}

Enclosing function source (line numbers start at {fn_start}):
```c
{fn_source}
```

=== HANDOFF FROM THE CONSTRAINT EXTRACTOR ({fmt}) ===
{handoff}
=== END OF HANDOFF ===

Budget for this task: {max_exec} program executions, {max_tokens} tokens in total.
Write and run a first program."""

# --------------------------------------------------------------------------- verifier
VERIFIER_SYSTEM_COMMON = """\
You are the Verifier in a three-agent team (Extractor -> Generator -> Verifier).
You receive the Extractor's handoff, the goal, the executed program and its EXECUTION RECORD
(per-call errno, coverage of the target function, functions hit, probe values recorded at runtime).
Decide, using only the execution record, whether the target object reached the expected state at the
target moment, check each constraint from the handoff (satisfied / violated / unknown, with the
evidence from the record), identify where execution diverged from the required path, and tell the
Generator concretely what to change next."""

VERIFIER_SYSTEM_ST = VERIFIER_SYSTEM_COMMON + """

FORMAT: reply with ONE JSON object only:
{"goal_satisfied": true|false,
 "constraints": [{"id": "C1", "status": "satisfied|violated|unknown", "evidence": "..."}],
 "divergence": "where/why execution left the required path",
 "next_steps": ["concrete change 1", "..."]}
Use the constraint ids from the handoff; you may add new ids N1, N2... for constraints you discover."""

VERIFIER_SYSTEM_FT = VERIFIER_SYSTEM_COMMON + """

FORMAT: reply with a natural-language report to the Generator (prose and/or bullets). Do NOT use JSON."""

VERIFIER_TASK = """\
Goal: {goal}
Target: {file}:{line} in {function}()

=== HANDOFF FROM THE CONSTRAINT EXTRACTOR ({fmt}) ===
{handoff}
=== END OF HANDOFF ===

=== EXECUTED PROGRAM ({program_id}) ===
{program}
=== EXECUTION RECORD ===
{record}
=== END ==="""

# --------------------------------------------------------------------------- analysis judges
JUDGE_ATOMIZE = """\
Below is a handoff note written by an agent about kernel state constraints for reaching a target.
List every distinct atomic constraint it states (one requirement per item). Do not add anything that is
not stated. Reply with JSON: {{"constraints": [{{"text": "...", "has_value": bool, "has_when": bool,
"has_how": bool, "has_evidence": bool}}]}}
has_value: a concrete required value is given; has_when: the moment/ordering is given; has_how: a
concrete userspace action is given; has_evidence: a file:line citation is given.

NOTE:
{note}"""

JUDGE_MATCH = """\
Reference constraint list (ids R1..Rn) for one kernel target:
{reference}

A handoff message from an agent:
<<<
{handoff}
>>>
For EACH reference constraint, decide whether the handoff conveys it:
- "full": the requirement is conveyed with its concrete value/moment where the reference has one;
- "partial": the requirement is mentioned but a key detail (value, moment/order, or how) is missing or vague;
- "absent": not conveyed (or contradicted).
Reply with JSON: {{"items": [{{"id": "R1", "status": "full|partial|absent", "missing": "what is missing",
"quote": "short supporting phrase from the handoff or empty"}}]}}"""

JUDGE_DEDUP = """\
Two lists of kernel state constraints for the same target. List A (ids A*) and list B (ids B*).
Merge them into one de-duplicated reference list: two items are the same if they state the same
requirement on the same object (details may differ). Reply with JSON:
{{"reference": [{{"id": "R1", "text": "merged requirement incl. value and moment", "category": "...",
"sources": ["A3", "B1"]}}]}}
Categories: config, entry, resource, object_state, value, ordering, permission, environment, concurrency.

List A:
{a}

List B:
{b}"""

JUDGE_EXEC = """\
Reference constraints for a kernel target:
{reference}

A syzkaller program and its execution record:
=== PROGRAM ===
{program}
=== RECORD ===
{record}
=== END ===
For each reference constraint decide from the record whether it was satisfied in this execution:
"satisfied" | "violated" | "unknown". Reply with JSON:
{{"items": [{{"id": "R1", "status": "...", "evidence": "..."}}]}}"""

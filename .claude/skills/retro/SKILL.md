---
name: retro
description: Read the agent traces from recent sessions and turn repeated failures into fixes in the layer that owns them (a hook, check, tool, rule or skill). Use weekly, after a rough session, or when the same mistake keeps coming back.
argument-hint: "[days, default 14]"
disable-model-invocation: true
---

# Retro: fix the class of failure, not the output

## 1. Read the evidence
Days to cover: $ARGUMENTS (14 if empty). Run
`python .claude/hooks/trace_summary.py --days <days>` and read the
report. If something in it needs detail, open the raw lines in
`.claude/traces/<session>.jsonl` (one JSON object per line).

## 2. Diagnose each pattern
For each item that happened more than once (a failure in 2+ sessions, a stall,
a blocked edit, a command that keeps erroring, a file edited 5+ times), name
the layer that owns it, using the first matching row:

| Symptom in the traces | Layer | Typical fix |
|---|---|---|
| Couldn't see or reach something (logs, data, a command) | harness: tools | a script in the repo's `scripts/` or `tools/` folder, or an allowed command |
| Retried an approach that already failed | harness: memory | a `never:` line in CURRENT.md, a Lessons learned line |
| Edited something it shouldn't (blocked_edit) | harness: walls | keep the block; if it keeps happening, make the reason in the hook's message clearer |
| Same check failure across sessions | loop: check | a test that catches it earlier, or a lint rule |
| Stalls / budget exits | loop: framing | a better `/spec` or `/fix` contract; a missing fact in docs |
| Test guard hits | loop: judge | find out why the test looked wrong; fix the test or the spec |
| One file edited over and over | graph: split | split the task, or the file |

## 3. Propose, smallest first
Give me a numbered list: pattern -> evidence (counts, dates, one headline) ->
layer -> the concrete change (file and the exact line or rule). Prefer, in
order: a check or hook a machine enforces, a tool, a path-scoped rule, a
CLAUDE.md line. Never a line that only says "be careful".

## 4. Apply what I approve
Use `/add-rule` for rules. Make hook or test changes on a branch, run the
check, and show me the diff. Don't delete traces.
The next sync overwrites any `.claude` file that also exists under
`../_claude-kit/kit/`. Propose those changes as a diff to the kit copy, and
let me run the sync.

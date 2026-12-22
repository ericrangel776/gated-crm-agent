---
name: fix
description: Fix a bug test-first with a contract, a failing test, evidence-based exits and a 2-attempt cap. Use for any bug report, failing behavior or GitHub issue, instead of editing code straight away.
argument-hint: "<bug in a sentence, or an issue number>"
---

# Fix it, test first

Bug: $ARGUMENTS (if it is an issue number, read it with `gh issue view`)

The Stop hook re-runs the project check every time you try to finish, stops you
after the same failure twice, and blocks weakened tests. This skill is the
part of the loop the hook can't do: framing the task and writing the check first.

## 1. Contract (before touching code)
Write this to `docs/notes/CURRENT.md` (create it if missing) and show it to me:

```
goal:        <the user-visible behavior that must change>
constraints: <files/folders you may touch; what must not change>
done_when:   - a new test reproduces the bug and FAILS on the current code
             - the same test passes after the fix
             - the full check (CLAUDE.md Commands) is green
tried:       (empty)
known:       (facts you confirmed, with file:line)
never:       (approaches ruled out, and why)
```
If you can't write `done_when` as commands, you don't understand the bug yet:
ask me one question instead of guessing.

## 2. Red
Write the smallest test that reproduces the bug. Run it and show the failing
output. A test that already passes proves nothing: change it until it fails
for the reason in the bug report.

## 3. Green
Fix the cause, not the symptom. Run the new test, then the full check.
After each failed attempt add one line to `tried:` in CURRENT.md:
`<approach> -> EXPECTED <x> SAW <y> (<file:line>)`. Read `tried:` before every
new attempt and don't repeat an approach that's already there.

## 4. Exits (stop at the first that applies)
- **Success**: every `done_when` line has evidence from a command you ran.
- **Stall**: same result twice -> stop, report the contract, `tried:`, and what
  you think is missing. Don't try another variation of the same idea.
- **Budget**: 2 attempts -> stop and report the same way.

## 5. Report
A checklist of `done_when` lines -> PASS/FAIL -> the command and its key output
line. For anything non-trivial, hand the diff and the `done_when` list to the
`verifier` subagent before reporting. Then move CURRENT.md's contract to
`docs/notes/archive/` if the fix is done, and suggest `/add-rule` if the bug
came from a mistake that could happen again.

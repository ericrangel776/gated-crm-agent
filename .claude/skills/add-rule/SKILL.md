---
name: add-rule
description: Turn a mistake or a hard-won lesson into one durable rule in CLAUDE.md "Lessons learned" (or a hook or test when it can be enforced). Use right after a mistake is found, when the user says "remember this" about how to work, or when a lesson shows up in notes for the second time.
argument-hint: "[what went wrong, in a sentence]"
---

# Add a rule

Lesson: $ARGUMENTS (if empty, use the most recent mistake or correction in this conversation)

Goal: the next session avoids this mistake without reading any notes. Lessons that only live in
`docs/notes/` or a spec's Result section are forgotten; CLAUDE.md is loaded every session.

## Steps
1. State the mistake in one sentence: what happened, what it cost, and the root cause (not the
   symptom). If the cause is unclear, ask the user instead of guessing.
2. Pick the strongest place that fits, in this order:
   - **Enforced**: a test, a hook (`.claude/hooks/config.json` `protected_paths`, the format/lint
     commands) or a CI step. Prefer this when a machine can check it. Propose it to the user;
     `.github/workflows/` is protected, so the user makes CI changes.
   - **Path-scoped**: `.claude/rules/*.md` when it only matters for some files (Python, tests).
   - **CLAUDE.md "Lessons learned"**: everything else about how to work in this repo.
   - **User-level memory**: only facts about the user or across projects, not repo rules.
   If the project is synced from `../_claude-kit/`, the next sync overwrites any `.claude` file
   that also exists under `../_claude-kit/kit/`, and any `config.json` key set in
   `../_claude-kit/projects/<project>.json`. Propose those changes as a diff to the kit file and
   let the user run the sync. A new rule file in the project is safe.
3. Read the "Lessons learned" section of CLAUDE.md, or add that heading at the end of the file
   if it is missing. If a line already covers this, sharpen that line
   instead of adding one. If a line contradicts it, ask the user which one holds.
4. Write the rule as one imperative line (two at most): the action, then the reason in a few
   words, so it can be judged later. Name the file, command or flag exactly.
   Bad: "Be careful with eval numbers." Good: "Quote result numbers from the run file or spec
   Result, never from memory, because retyped numbers drift."
5. Keep the section short: past about 15 lines, merge related lines or remove ones now enforced
   by a test or hook, and tell the user what you pruned.
6. Show the user the added or changed line(s). Don't commit unless they ask; when they do, use a
   branch (never main) and a `docs:` or `chore:` commit.

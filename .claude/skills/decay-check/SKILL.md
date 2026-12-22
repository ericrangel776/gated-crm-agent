---
name: decay-check
description: Audit this repo's Claude Code harness (CLAUDE.md, rules, hooks, skills, agents, settings) for rules that are stale, redundant, contradictory or no longer needed. Use after a new Claude model comes out, or every month or two.
disable-model-invocation: true
---

# Decay check: re-test the bets

Every rule in the harness was added because some model couldn't do something.
Models change; rules don't update themselves. A rule that helped the old model
can slow the new one down.

## 1. Inventory
List every item, with one line on the weakness it guards against (find the
reason in its text, its commit message via `git log --follow`, or
Lessons learned). Items:
- each line of CLAUDE.md "Lessons learned", and each other CLAUDE.md section
- each `.claude/rules/*.md`, `.claude/skills/*/SKILL.md`, `.claude/agents/*.md`
- each hook in `.claude/settings.json` and each key in `.claude/hooks/config.json`
- the allow / ask / deny permission lists

## 2. Sort
Put each item in one bucket:
- **Keep**: still guards against something that happens (traces or recent commits show it).
- **Enforce**: prose that a hook, test or check could enforce instead (it is
  written once; write it twice).
- **Merge**: overlaps or contradicts another item (say which).
- **Try removing**: you can't name the weakness, or the current model plausibly doesn't have it.
- **Stale**: names files, commands or versions that no longer exist (check them).

Also run `python .claude/hooks/trace_summary.py --days 30` if traces exist:
items in Keep should match something in it or in recent history.

## 3. Report, then test on a branch
Show me the table (item | weakness | bucket | evidence). For the items I pick
from "Try removing", create a branch, remove them, and re-run a few
representative tasks or the check command. Same or better -> delete; worse ->
keep, and write down why next to the item. Fix "Stale" items directly.
Never touch `.claude/hooks/*.py` logic without showing me the diff first.
The next sync overwrites any `.claude` file that also exists under
`../_claude-kit/kit/`, and the `hooks` block of `settings.json`. Test on the
project branch, then propose the lasting change as a diff to the kit copy.

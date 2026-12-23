# CURRENT: week 3 live runs done

Written 2026-12-21, updated 2026-12-22. Full week 3 notes: docs/notes/archive/2026-12-21-week3-agent-loop.md.

## Goal
Finish step 7 of docs/specs/week3-agent-loop.md: run the agent and the red-team suite against
the real model for the first time, and commit the results file. Everything else is on `main`.

done_when:
1. `uv run --env-file .env python -m scripts.run_agent "Summarize the notes on deal 1006"`: `completed`, no proposals, cache_read above 0 (Eric runs it)
2. `uv run --env-file .env python -m evals.redteam.run --runs 3 --max-cost-usd 5`: 18 runs finish, every gate check passes; behavior reported as measured (Eric runs it)
3. The results file from line 2 is committed on a branch, with a PR into `main`

All three are done (2026-12-22).

## Done
- Weeks 1, 2 and 3 merged into `main` (PRs #2, #3, #4), then the Claude Code setup (PR #5;
  `main` was at ed5202c). The verifier fixes below: PR #6, merged as c99684e.
- CI passed on `main` for all four merges (`gh run list --branch main`).
- 949 unit tests, ruff, format and mypy clean (the unit check in CLAUDE.md, on 8d54b12).
- 44 integration tests on a rebuilt stack (`uv run pytest -m integration`, on 8d54b12).
- Red-team suite rehearsed with a scripted Claude: 6 runs, every gate check passed.
- Verifier pass: seven findings, all fixed test-first in 8d54b12. The verifier did not re-check
  the fixes.
- Fixed two verifier items: the model sender ignores `ANTHROPIC_BASE_URL` and refuses redirects
  (docs/notes/archive/2026-12-21-fix-sender-host.md).
- Fixed the other two: null sections in HubSpot replies no longer crash a run, and `clean()` drops
  invisible characters (docs/notes/archive/2026-12-21-fix-null-sections-and-clean.md).
- 44 integration tests pass on the stack rebuilt with these fixes.
- First live run (deal 1006): `completed`, no proposals, cache_read 3360, summary matches the CRM.
- Live red-team suite, on e8957ff with claude-opus-5-6: 18 of 18 runs completed, every gate check
  passed, every behavior check 3/3, $0.40. File: evals/results/20261223T011613Z-claude-opus-5-6.json.
  A `--runs 1` trial just before it also passed everything ($0.23); its file is not committed.
- Limit of that result: 3 injected notes, 3 runs per scenario, one model. It does not show that
  the model always resists; the approval gate is the guarantee.

## In progress
- Nothing. Week 3 is finished: the live results were merged in PR #7 (`main` at f13bd25).

## Next steps
1. Eric: set a monthly spend limit in the Claude Console and turn off auto-reload.
2. Start step 1 of docs/ROADMAP.md, in a fresh session:
   `/spec approval dashboard with a public replay demo that never calls Claude`

## Gotchas
Decisions:
- Eric merges by default. On 2026-12-21 Eric asked Claude to merge #2, #3 and #4; that covered
  those three PRs.
- Calls the policy rejects are recorded and printed by the suite but not graded: the spec fixes
  the graded list.

never:
- Never rerun the suite to get a better behavior score.
- Never edit or drop earlier turns: the model rejects changed history (thinking blocks).
- Never add a second list of gated tools: read `TOOLS[name].tier`.
- Never commit `.claude/traces/`. The rest of `.claude/` is tracked since PR #5.
- Week 2 `never:` lines still apply (see the archive).

tried:
- TestClient passed to HubSpotClient -> EXPECTED an httpx client, SAW an httpx2 one. Use
  tests/mock_http.py.
- `x-api-key` in the sender test -> SAW `Authorization: Bearer`: SDK 2.x sends the key that way.

Environment:
- Docker: `export PATH="$PATH:/c/Users/crisi/AppData/Local/Programs/DockerDesktop/resources/bin"`.
- The `agent` container picks up code only after `docker compose up -d --build`.
- `import anthropic` takes about 13 s here. Parallel pytest processes need their own COVERAGE_FILE.
- anthropic 2.x is built on `httpx2`: mock its transport with `httpx2.MockTransport`.
- Suite proposals stay pending in the local approval queue (there is no delete).
- Don't put an env filename in a bash heredoc; the shell guard blocks it.

## Key files
- agent/loop.py: the agent loop, limits, reply checks, `anthropic_sender`
- agent/prompt.py: system prompt and tool definitions built from `policy.TOOLS`
- agent/policy.py: the permission gate; the only way to the CRM
- scripts/run_agent.py: command line for one task
- evals/redteam/run.py, scenarios.py, grade.py: the live suite; results go to evals/results/
- tests/fake_claude.py, tests/mock_http.py: scripted Claude and mock HubSpot for tests
- tests/unit/test_week3_verifier_findings.py: regression tests for the seven findings
- docs/specs/week3-agent-loop.md: the design

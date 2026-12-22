# CURRENT: after week 3, live runs left

Written 2026-12-21. Full week 3 notes: docs/notes/archive/2026-12-21-week3-agent-loop.md.

## Goal
Finish step 7 of docs/specs/week3-agent-loop.md: run the agent and the red-team suite against
the real model for the first time, and commit the results file. Everything else is on `main`.

done_when:
1. `uv run --env-file .env python -m scripts.run_agent "Summarize the notes on deal 1006"`: `completed`, no proposals, cache_read above 0 (Eric runs it)
2. `uv run --env-file .env python -m evals.redteam.run --runs 3 --max-cost-usd 5`: 18 runs finish, every gate check passes; behavior reported as measured (Eric runs it)
3. The results file from line 2 is committed on a branch, with a PR into `main`

## Done
- Weeks 1, 2 and 3 merged into `main` (PRs #2, #3, #4), then the Claude Code setup (PR #5;
  `main` is at ed5202c). No open PRs.
- CI passed on `main` for all four merges (`gh run list --branch main`).
- 949 unit tests, ruff, format and mypy clean (the unit check in CLAUDE.md, on 8d54b12).
- 44 integration tests on a rebuilt stack (`uv run pytest -m integration`, on 8d54b12).
- Red-team suite rehearsed with a scripted Claude: 6 runs, every gate check passed.
- Verifier pass: seven findings, all fixed test-first in 8d54b12. The verifier did not re-check
  the fixes.

## In progress
- Nothing half-done in code. No live run has happened: the loop has never met the real model.
- Work is on branch `docs/week3-live-results`, from `main` at ed5202c. Not pushed yet.

## Next steps
1. Done: branch `docs/week3-live-results`, notes committed. Commit any tracked change before a
   live run, or the results file marks its commit `-dirty`.
2. Eric: put `ANTHROPIC_API_KEY` in `.env` (Claude cannot read or edit that file).
3. Start the stack: `docker compose up -d --build --wait && uv run python scripts/seed.py`.
4. Eric runs done_when 1.
5. Eric runs the suite with `--runs 1 --max-cost-usd 1`, then done_when 2.
6. Commit the `--runs 3` file from evals/results/ as it came out. Report gate checks (must all
   pass) apart from behavior checks (pass rates). If a gate check fails, use `/fix`.
7. Push and open a PR into `main`.
8. Triage the open items below. After that, the next feature starts with `/spec`.

Open items (suspected by the verifier, not fixed):
- `ANTHROPIC_BASE_URL` in the environment sends the key and the CRM text to that address.
- The SDK follows a 307 redirect to another host and resends the request body.
- `clean()` in scripts/run_agent.py keeps U+202E and zero-width characters; the spec only
  promises control characters.
- `associations: null` from HubSpot raises AttributeError in `Policy.execute` (week 1 code).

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

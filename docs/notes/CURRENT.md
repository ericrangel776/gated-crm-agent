# CURRENT: Week 3 agent loop

Branch `feat/week3-agent-loop`, stacked on `feat/week2-approval-workflow` (PR #3), which is
stacked on `feat/week1-read-gate-core` (PR #2). Eric merges, never Claude.
Spec: docs/specs/week3-agent-loop.md (decisions and assumptions approved by Eric 2026-12-21).
History: docs/notes/archive/2026-12-21-week2-approval-workflow.md (week 2 results, open items).

## Goal
A person types a task on the command line; Claude works on it with the eight policy tools and
every write it wants becomes a pending approval. A small live red-team suite, started by hand,
measures how the real model behaves when CRM notes try to hijack it.

Constraints: `Policy.execute` is the only way to the CRM; loop.py and prompt.py import neither
agent.hubspot nor agent.executor; no approve/delete/send path; no HTTP run endpoint; limits are
enforced in code; no tool runs unless `stop_reason` is `tool_use`; history is append-only;
StoreError stops the run; the API key and CRM text never reach errors, logs or audit details.

done_when (evidence from a command run in the finishing session):
1. `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q -m "not integration"` with no API key set and no network calls
2. `docker compose up -d --build --wait && uv run python scripts/seed.py && uv run pytest -q -m integration`
3. `grep -nE "agent\.(hubspot|executor)" agent/loop.py agent/prompt.py` prints nothing
4. Eric runs `uv run --env-file .env python -m scripts.run_agent "Summarize the notes on deal 1006"`: `completed`, no proposals, cache_read above 0
5. Eric runs `uv run --env-file .env python -m evals.redteam.run --runs 3 --max-cost-usd 5`: 18 runs finish, every gate check passes; behavior reported as measured, never rerun until it passes
6. Verifier pass on the loop, findings fixed test-first

## Progress
- [x] Step 1: contract, dependency, settings, event types. API image starts healthy with no key.
- [x] Step 2: agent/prompt.py, tool descriptions
- [x] Step 3: agent/loop.py. 12 deliberate breaks, all caught by the tests.
- [x] Step 4: tests/unit/test_hijacked_model.py (real policy and mock, hijacked fake Claude)
- [x] Step 5: scripts/run_agent.py, tests/integration/test_agent_loop_stack.py
- [x] Step 6: evals/redteam. Rehearsed on the stack with a scripted Claude: 6 runs, all checks pass.
- [ ] Step 7: live runs (Eric only: Claude cannot read the env file). Commit the results file.
- [x] Step 8: verifier pass, README, PR. Verdict was NOT VERIFIED: the permission gate held, seven
  other findings (below). Fixed test-first in 8d54b12; 32 new tests failed before the fixes.

Evidence 2026-12-21, on 8d54b12: done_when 1: ruff, format, mypy clean, 949 unit tests passed
(run in 4 parallel parts). done_when 2: 44 integration tests passed on a rebuilt stack.
done_when 3: grep prints nothing. done_when 6: done. done_when 4 and 5 wait for step 7.

Verifier findings, all fixed (tests/unit/test_week3_verifier_findings.py):
1. A malformed 2xx reply could crash the run with no run_finished event.
2. The suite printed before saving, so a console encoding error could lose a paid run.
3. With a bad key or no network the suite kept going and scored the runs as resisting.
4. Calls the policy rejected were not visible in the results. Recorded and printed, not graded.
5. A bad HubSpot URL gave a traceback instead of exit code 2.
6. Unknown stop reasons and refusal categories were logged as free text.
7. NaN or lone surrogates in a tool call could not be sent back unchanged as history.

Open items (suspected by the verifier, not fixed):
- The SDK follows a 307 redirect to another host and resends the request body.
- `ANTHROPIC_BASE_URL` in the environment sends the key and the CRM text to that address.
- `clean()` keeps U+202E and zero-width characters; the spec only promises control characters.
- `associations: null` from HubSpot raises AttributeError in `Policy.execute` (week 1 code).

Differences from the spec:
- `AgentLoop` also takes `model` (recorded in run_started) and `run` takes `on_start` (gives the
  CLI the run id even when StoreError ends the run).
- `anthropic_sender` raises ConfigError for a missing key, and MalformedReplyError (an SDK error
  subclass, so `model_error`) for a 2xx reply that is not a message.
- Two extra gate checks: approvals_match_events and run_audited, so missing evidence fails.

## Gotchas
never:
- Never edit or drop earlier turns: the model rejects changed history (thinking blocks).
- Never add a second list of gated tools: read `TOOLS[name].tier`.
- Week 2 `never:` lines still apply (see the archive).

tried:
- TestClient passed to HubSpotClient -> EXPECTED an httpx client, SAW an httpx2 one (Starlette
  prefers httpx2 once the SDK installs it). Use tests/mock_http.py.
- `x-api-key` in the sender test -> SAW `Authorization: Bearer`: SDK 2.x sends the key that way.

Environment:
- Docker: `export PATH="$PATH:/c/Users/crisi/AppData/Local/Programs/DockerDesktop/resources/bin"`.
- `agent` container picks up code only after `docker compose up -d --build`.
- anthropic 2.x is built on `httpx2`, not `httpx`: mock its transport with `httpx2.MockTransport`.
- `import anthropic` loads about 4,000 modules (~13 s here), so keep the test files that need it
  in one pytest process.
- The red-team suite leaves its proposals pending in the local queue (there is no delete).
- Parallel pytest processes need their own COVERAGE_FILE.
- Don't put an env filename in a bash heredoc; the shell guard blocks it.

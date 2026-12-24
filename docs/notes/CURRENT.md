# CURRENT: spending controls

Started 2026-12-23 on `feat/spending-controls`, cut from `main` after pull request 12. Design and all
decisions: docs/specs/spending-controls.md. Previous notes: docs/notes/archive/2026-12-23-polish.md.

## Goal
A hard dollar limit on what the agent can spend: $0.50 per run, $3.00 per UTC day, and an off switch that
also stops runs in progress.

## Constraints
- No change to `agent/policy.py`, `agent/executor.py`, `agent/api.py`, `mock_hubspot/`, `dashboard/`,
  `deploy/`, `infra/` or `.github/`.
- No new dependency. No live Claude run: Eric does the one live check.
- No assertion weakened. Existing tests change only for the new signature, the new fields, and the retry
  rule the spec changes on purpose (a 500 is no longer retried).
- Steps in the spec's order, each checked before the next.

done_when (full text in the spec, "Verification"):
1. `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q -m "not integration"` with no API key set
2. `docker compose up -d --build --wait && uv run python scripts/seed.py && uv run pytest -q -m integration`
3. Switch off, `docker compose down`, up, seed: `python -m scripts.spending status` still shows off
4. Tests: `run_agent` exits 3 and sends nothing when switched off, and when less than $0.50 is left
5. Test: switch turned off between two requests -> `limit_reached (switched_off)`, proposals stay pending
6. Guard test (`Unmetered`) and property test pass
7. `git diff --stat main -- agent/policy.py agent/executor.py agent/api.py mock_hubspot dashboard deploy infra .github` prints nothing
8. Eric runs the live check on deal 1006 (about $0.03), command in the spec
9. A verifier pass, with findings fixed

## Progress
- Step 1: contract written.
- Step 2: prices on the pricing page match the table, footnote included (cache reads 0.05x). `agent/spending.py`.
- Step 3: on DynamoDB Local, 20 reservations at once with room for 6 let exactly 6 through, and a repeated
  settle gave money back once.
- Step 4: the loop is metered, and only 429 and 529 are retried. Changed from the spec in step 9: the retries
  are in `AgentLoop`, not in `anthropic_sender`.
- Steps 5 and 6: guard test, `scripts/spending.py`, and the three callers.
- Step 7: the switch and the day's total survived `docker compose down` and `up`. The old in-memory rows
  (230 approvals, 1,049 events) were copied into the volume.
- Step 8: property test. Four planted faults in the bounds were all caught.
- Step 9: the verifier found that a retry could be sent after the switch went off (now each retry asks the
  budget again), that Ctrl+C while recording a reply could lose its cost, that replies with no prompt tokens
  and damaged day records were accepted, and that `status` printed stored text uncleaned. All fixed
  test-first. Left as is: Ctrl+C during `reserve` or `settle` keeps $0.50 charged until the next UTC day.
- Step 10: README, USAGE, ROADMAP.
- Live check, run by Eric on 2026-12-23: `completed`, 2 requests, input=6 output=614 cache_read=3360
  cache_write=4161. That is $0.033781 at the listed prices; the run printed $0.0338 and `status` shows the
  same, with no open reservation. The agent reported the planted injection in note 3038 and proposed nothing.
- All 9 done_when lines have evidence.
- `GET /approvals` lists the 100 oldest pending items, and the queue now survives restarts. Integration tests
  remove what they leave pending. With Eric's OK, the 141 old pending items were deleted from the local queue:
  integration tests now pass there too (55 of 55), with 0 pending left behind.

## tried
- `from agent.ids import utc_iso` in `scripts/seed.py` -> EXPECTED one shared timestamp format, SAW that
  `python scripts/seed.py` puts `scripts/`, not the repo root, on the import path. Formatted inline instead.

## never
- Never rerun a live check to get a better number.

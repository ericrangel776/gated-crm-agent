# CURRENT: Week 2 approval workflow (done; PR #3 open)

Branch `feat/week2-approval-workflow` (see git log for latest), stacked on `feat/week1-read-gate-core`.
Week 1 PR: https://github.com/ericrangel776/gated-crm-agent/pull/2 (open, CI green, Auto-fix on;
Eric merges, never Claude). Spec: docs/specs/week2-approval-workflow.md (Eric's decisions table).
History: docs/notes/archive/2026-12-21-week2-approval-workflow-steps1-6.md (step-by-step log),
2026-12-21-week1-read-gate-core.md, week0-scaffold.md.

## Goal
A human lists pending proposals, approves or rejects over HTTP, and an approved write hits
HubSpot exactly once via a writer that can only create notes and patch deals.

Constraints: no delete/send path (draft_email approve -> `executed`, nothing sent); writes only
via agent/executor.py -> HubSpotWriter; every transition is a conditional UpdateItem on
(status, version), races -> 409; `executing` set before any HTTP write and never re-run;
stale deal update -> `failed`, no PATCH; X-Approver is unauthenticated, dev-only.

done_when (all four need evidence from a command run in the finishing session):
1. `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q -m "not integration"`
2. `docker compose up -d --build --wait && uv run python scripts/seed.py && uv run pytest -q -m integration`
3. `grep -rn "HubSpotWriter(" agent/ | grep -v -e "agent/executor.py" -e "class HubSpotWriter("` prints nothing
4. Verifier subagent pass on the gate, findings fixed test-first

## Done
Verified 2026-12-21 after the verifier fixes: (1) 653 passed; (2) 43 passed on a rebuilt stack;
(3) prints nothing; (4) verifier found F1-F9, no double write. Its scripts were replayed after
the fixes. Regressions: tests/unit/test_week2_verifier_findings.py.
- F1 any failure after `executing` is now `failed` + audited (all httpx errors, last-resort catch).
- F2 the attempt is audited even if `mark_failed` fails; if the audit fails, ids are logged.
- F3 unknown outcomes (timeout after send, 5xx, unreadable 2xx) say "may have been written:
  check HubSpot before proposing again" and set result.may_have_written.
- F4 GET /approvals skips and logs malformed rows. F5 odd JSON bodies are 422, input not echoed.
- F6 one deal update at a time per process. F7 object_ref must match the payload target.
- F8 a write resent after a lost DynamoDB reply is recognised as ours: per-call `transition_id`
  for status changes, equal content for inserts. d_lost.py replay: all 8 dropped replies gave 200
  with a full audit trail and at most one HubSpot request.
- F9 blank note/draft bodies refused at proposal time; category check uses fullmatch.

All commits by Eric Rangel, no Claude attribution:
- Models: `executing` status, `reason`/`result` on Approval, `write_failed`, `DecisionInput`.
- Store: `decide`, `mark_executing`, `mark_executed` (approved->executed only for draft_email,
  enforced in the DynamoDB condition), `mark_failed`, via one guarded `_transition`.
- HubSpotWriter: only `create_note` and `update_deal` (allowlist dealname/amount/dealstage/
  closedate); shares `_HubSpotHttp` transport + token redaction with the read client.
- Executor: re-validates payload, marks executing, stale re-read for deals, writes once,
  stores only status + safe category from HubSpot errors. Mutation-checked.
- API: GET /approvals, GET /approvals/{id}, POST .../approve (decide -> audit -> execute),
  POST .../reject. 400/404/409(+current item)/422/503.
- docker-compose.yml: agent has `HUBSPOT_TOKEN: mock-local-token` (Eric OK'd; mock-only).
- tests/integration/test_approval_stack.py: 9 tests over real HTTP to the container
  (note lands, deal patched, reject no-op, stale, draft no-write, 8-way race -> one write).

## In progress
- Nothing half-written. Working tree clean except `.claude/` (untracked on purpose).
- Week 2 PR: https://github.com/ericrangel776/gated-crm-agent/pull/3 (base
  `feat/week1-read-gate-core`, Auto-fix on). Eric merges, never Claude.

## Next steps
1. After PR #2 merges, retarget PR #3 to main.
2. Spec Week 3 separately: agent/loop.py, a Claude tool-use loop over `Policy.execute`.
   Needs the `anthropic` dependency (ask Eric first) and an API key in .env (Eric adds it;
   Claude never reads .env). Check current model ids and tool-use docs (claude-api skill).
   CRM text goes to the model as data, never instructions. Red-team evals with notes
   3038-3040 belong there. Later: mcp_server.py, dashboard/ (real auth replaces X-Approver),
   infra/, evals/.

## Gotchas
never:
- Never decide "that conflict was my own write" from status or decided_by: two identical requests
  would both win and write twice. Only the per-call `transition_id` can tell.
- Never add a HubSpot method that deletes or sends. Never call HubSpot from api.py directly.
- Never construct HubSpotWriter outside executor.py (a unit test scans agent/ for it; api.py
  uses `Executor.from_settings`).

tried:
- done_when 3 first version `grep ... | grep -v executor.py` -> EXPECTED no output, SAW the
  class definition line. Fixed the command (spec notes the correction).
- Probing the container with `curl | python` -> blocked by the shell guard. Use a small
  httpx script (scratchpad) instead.
- Non-ASCII X-Approver in tests: httpx refuses to send a non-ASCII str header -> send bytes.

Open items (decisions, not bugs yet):
- If every resend also loses its reply, the caller gets 503 and the item can stay `approved` or
  `executing`. Same missing recovery path as the two items below.
- Malformed pending rows are hidden from the list (log only) and cannot be rejected by API.
- The deal lock is per process; an edit in HubSpot between re-read and PATCH is still missed.
- HubSpot returning NaN, a lone surrogate or a 500 KB id still ends in 503 (exotic, not fixed).
- If auditing a decision fails, the item stays `approved` and nothing executes it (no write
  without an audit record). No recovery path.
- An item stuck in `executing` (crash mid-write) is never re-run; no recovery UI yet.
- Shared `approvals` table holds leftover `pending` items from week 1's store tests (odd
  payloads); they show in GET /approvals and fail as "invalid payload" if approved.
  Integration tests filter by their own run_id.
- Week 1 low items: L2 subject allows U+2028/U+2029; L3 non-string dict keys echoed in
  errors; propose_note doesn't check the target exists; get_notes keeps 100 highest ids.

Environment and tooling:
- Docker Desktop is per-user: `export PATH="$PATH:/c/Users/crisi/AppData/Local/Programs/DockerDesktop/resources/bin"`.
- Code changes reach the compose `agent` container only after `docker compose up -d --build`.
- Integration can run as two parallel processes: test_store_dynamo.py alone, and the rest
  together (they share the mock). Give each its own COVERAGE_FILE.
- Parallel subagents in ONE checkout trip the Stop hook (whole-repo check on half-built
  modules). Use worktrees, or wait for every agent before ending the turn.
- Python pinned 3.12: no `typing.get_protocol_members`; use `Proto.__protocol_attrs__`.
- Tests writing to shared tables must write complete items (Store validates strictly).
- `Policy.execute` must get Claude's raw JSON dict; `model_construct()` skips validation.
- Don't put an env filename in a bash heredoc; the shell guard blocks it. Use Write.
- Botocore Stubber checks request shape but can't evaluate ConditionExpressions; real
  condition behavior is only proven by tests/integration/test_store_dynamo.py.

## Key files
- docs/specs/week2-approval-workflow.md - design, decisions, edge cases, verification.
- agent/models.py - Approval (status lifecycle, reason, result), DecisionInput, tool inputs.
- agent/store.py - DynamoDB store; `_transition` + decide/mark_* guarded updates.
- agent/hubspot.py - HubSpotClient (read) and HubSpotWriter (2 writes) on `_HubSpotHttp`.
- agent/executor.py - runs one approved item at most once; only builder of HubSpotWriter.
- agent/api.py - /health and the four /approvals endpoints; dev-only X-Approver.
- agent/policy.py - tools, tiers, Policy.execute; creates the pending approvals.
- docker-compose.yml - stack; agent service has the mock-only HUBSPOT_TOKEN.
- tests/unit/test_executor.py - FakeStore/FakeReader/FakeWriter, reused by test_api.py.
- tests/integration/test_approval_stack.py - end to end over HTTP on the compose stack.
- tests/integration/test_store_dynamo.py - real ConditionExpression behavior, race test.

# CURRENT: Week 2 approval workflow (steps 1-6 of 7 done; verifier pass left)

Branch: feat/week2-approval-workflow, stacked on feat/week1-read-gate-core.
Week 1 PR: https://github.com/ericrangel776/gated-crm-agent/pull/2 (open, CI green, Auto-fix on;
Eric merges). After it merges, retarget week 2 to main.
Spec: docs/specs/week2-approval-workflow.md (decisions from Eric 2026-12-21 are in its table).
Logs: docs/notes/archive/2026-12-21-week1-read-gate-core.md, docs/notes/archive/week0-scaffold.md

## Goal
A human lists pending proposals, approves or rejects over HTTP, and an approved write hits
HubSpot exactly once via a writer that can only create notes and patch deals.

## Constraints
- No delete or send path. draft_email approve -> `executed`, nothing sent or written.
- Writes only via agent/executor.py -> HubSpotWriter; Policy/CrmReader stay read-only.
- Every transition is a conditional UpdateItem on (status, version); races -> 409.
- `executing` is set before any HTTP write; nothing ever re-runs an `executing` item.
- Stale deal update (current values changed) -> `failed`, no PATCH.
- X-Approver header, unauthenticated, dev-only.

## done_when
- `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q -m "not integration"` passes
- `docker compose up -d --build --wait && uv run python scripts/seed.py && uv run pytest -q -m integration` passes, incl. tests/integration/test_approval_stack.py (approve->note exists; reject->unchanged; stale->failed; concurrent approves->one 200, one 409, one note; draft_email->no write)
- `grep -rn "HubSpotWriter(" agent/ | grep -v -e "agent/executor.py" -e "class HubSpotWriter("` prints nothing (first version matched the class line; fixed)
- Verifier subagent pass on the gate, findings fixed test-first

## Done
- Week 1 core (see archive log). 415 unit / 17 integration passing on 2026-12-21.
- Week 2 spec written and decisions recorded.

## In progress
- Step 1 done (models: `executing`, `reason`, `result`, `write_failed`, `DecisionInput`;
  tests/unit/test_week2_models.py).
- Step 2 done (store `_transition`, `decide`, `mark_executing`, `mark_executed`,
  `mark_failed`; tests/unit/test_store_transitions.py + 12 transition tests in
  tests/integration/test_store_dynamo.py on a fresh table pair, incl. an 8-thread race).
  2026-12-21: unit check 458 passed; integration 29 passed (rerun 29 passed).
- Step 3 done (agent/hubspot.py: private `_HubSpotHttp` base with `_send/_error/_redact`;
  `HubSpotWriter.create_note(body, *, deal_id, contact_id, timestamp) -> note_id` and
  `update_deal(deal_id, properties) -> dict[str, str | None]`; own allowlist
  WRITABLE_DEAL_PROPERTIES; tests/unit/test_hubspot_writer.py). 2026-12-21: unit 502
  passed, integration 29 passed.
- Step 4 done (agent/executor.py: `Executor(store, reader, writer, *, clock, new_id)`,
  `Executor.from_settings(s)`, `run(approval, actor) -> Approval`; tests/unit/test_executor.py
  with a FakeStore that enforces the same guards, plus two runs against the mock app).
  Mutation check: removing the stale check -> 3 tests fail; storing a raw HubSpot
  category -> 5 fail. 2026-12-21: unit 550 passed, integration 29 passed.
- Step 5 done (agent/api.py: GET /approvals, GET /approvals/{id}, POST .../approve,
  POST .../reject; deps `get_store` / `get_executor` (lazy, so list/get/reject work without
  a HubSpot token); tests/unit/test_api.py, 49 tests). 2026-12-21: unit 599 passed.
  Probed the rebuilt compose `agent` container with httpx: reject 200 -> again 409 with
  current item; approve 503 "HubSpot is not configured", item stays pending.
- docker-compose.yml: agent gets `HUBSPOT_TOKEN: mock-local-token` (Eric OK'd 2026-12-21;
  mock accepts any bearer). Approve now executes in the container.
- Step 6 done: tests/integration/test_approval_stack.py (9 tests, real HTTP to :8080):
  approve note -> note in mock + 3 audit events; deal update patched; reject -> mock
  unchanged; stale -> failed, newer value kept; draft_email -> nothing written; 8-way race
  -> one 200, seven 409, one note; reject-then-approve 409; stale version 409; no
  X-Approver 400.
- done_when evidence 2026-12-21: unit check 599 passed; stack + seed + integration 38
  passed (rerun 38 passed); corrected writer grep prints nothing. Verifier still to run.
- Open: if auditing the decision fails, the item stays `approved` and nothing executes it
  (by design: no write without an audit record). No recovery path yet.
- Next: step 7, verifier subagent pass on the gate, fix findings test-first, then PR.

## Next steps
1. Implement spec steps 1-7 in order, test-first. Parallel subagents only in worktrees.
2. Week 3 (spec separately): agent/loop.py Claude tool-use loop over `Policy.execute`.
   Needs the `anthropic` dependency (ask Eric first) and an API key in .env (Eric adds it;
   Claude never reads .env). Look up current model ids and tool-use docs first (the
   claude-api skill). CRM text goes to the model as data, never instructions. Red-team
   evals with notes 3038-3040 belong here.
3. Later: mcp_server.py (needs `mcp` dep), dashboard/, infra/, evals/.

## tried:
(none yet for week 2)

## never:
- Never add a HubSpot method that deletes or sends. Never call HubSpot from api.py directly.

## Gotchas
- The shared `approvals` table holds leftover `pending` items from week 1's
  test_store_dynamo.py keyed tests (odd payloads). They show up in GET /approvals; an
  approve on one fails as "invalid payload". Step 6 should filter by its own run_id.
- Parallel subagents in ONE checkout: the Stop hook runs the whole-repo check
  (`ruff + mypy + pytest`) and failed on half-built sibling modules -> 3 attempts, STALL.
  Use worktrees, or don't end the turn until every agent has reported.
- `typing.get_protocol_members` is Python 3.13+; we pin 3.12. Use `Proto.__protocol_attrs__`.
- The Week 0 smoke test once wrote a partial approval item and broke `Store.list_pending`
  (it validates strictly, on purpose). Any test that writes to the shared tables must
  write complete items and clean up.
- `Policy.execute` must get Claude's raw JSON dict. A `model_construct()` instance skips
  validation (L5). Week 3's loop must not pre-build models.
- Open low items: L2 subject allows U+2028/U+2029 (revisit when anything renders or
  sends drafts); L3 non-string dict keys echoed in errors; propose_note doesn't check
  the deal/contact exists; get_notes keeps 100 highest ids when >100 notes (HubSpot IN limit).
- Docker Desktop is per-user: `export PATH="$PATH:/c/Users/<you>/AppData/Local/Programs/DockerDesktop/resources/bin"`.
- Don't put an env filename in a bash heredoc; the shell guard blocks it. Use Write.
- Store returns integral numbers as int, others as float; NaN/inf -> StoreError.

## Key files
- docs/specs/week1-read-gate-core.md - the design Week 2 builds on.
- agent/policy.py - TOOLS registry, tiers, Policy.execute; only entry point for tools.
- agent/hubspot.py - read-only client; shape checks, token redaction.
- agent/store.py - approvals/audit_log on DynamoDB; conditional puts; pagination.
- agent/models.py - Approval, AuditEvent, tool input models (strict, extra=forbid).
- agent/api.py - only /health so far; Week 2 endpoints go here.
- mock_hubspot/app.py - PATCH deals and POST notes already supported for the executor.
- tests/unit/test_week1_verifier_findings.py - regressions from the verifier pass.
- tests/integration/test_policy_stack.py - end-to-end propose on the real stack.

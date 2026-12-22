# CURRENT: Week 1 read + gate core

Spec: docs/specs/week1-read-gate-core.md · Branch: feat/week1-read-gate-core
Week 0 notes (fixture facts, mock vs real HubSpot open items): docs/notes/archive/week0-scaffold.md

## Goal
hubspot.py read client, store.py (approvals + audit_log), policy.py with the 8 tools.
GATED tools only queue a pending approval. No Claude API, no approve/execute.

## Constraints
- No new dependencies. No HubSpot write calls in hubspot.py. No delete/send/bulk tools.
- Leave .claude/ alone. No .env. Commits as Eric Rangel, no Claude attribution.
- Subagents each own their module + its tests; models.py tool inputs belong to policy.

## done_when
- [x] `uv run ruff check . && uv run ruff format --check . && uv run mypy` (39 files clean)
- [x] `uv run pytest -q -m "not integration"` (415 passed after verifier fixes)
- [x] `docker compose up -d --build --wait && uv run python scripts/seed.py && uv run pytest -q -m integration` (17 passed, rerun 17 passed)
- [x] Verifier subagent findings fixed test-first or written up here (see Verifier pass)
- [x] `git log main.. --format='%an %b' | grep -iE 'co-authored-by|anthropic|claude'` prints nothing (6 commits, all Eric Rangel)

## tried
- Parallel subagents in ONE checkout: EXPECTED each scoped check green while others work;
  SAW the Stop hook's whole-repo mypy fail on half-built sibling modules (3 attempts, STALL).
  Next time: one worktree per subagent, or don't end turns until all report.
- typing.get_protocol_members: SAW attr-defined under mypy; it is Python 3.13+ and we pin
  3.12. Use `Proto.__protocol_attrs__`.
- Week 0 smoke test wrote a partial approval item (no payload/run_id/requested_by): SAW
  Store.list_pending raise StoreError. Fix: smoke test writes a full item and deletes it.

## Verifier pass (tests/unit/test_week1_verifier_findings.py, all failed first)
Gate held: no HubSpot change, no tier bypass, no recipient injection, no path chars.
Fixed:
- B1 unhashable tool name (list/dict) made execute raise -> type check before lookup.
- B2/B3 2xx with null `properties` or association row without `toObjectId` crashed
  policy with no audit -> hubspot.py validates response shape, raises
  HubSpotError(MALFORMED_RESPONSE), policy audits it as tool_error.
- B4 token echoed in HubSpot `category` leaked into exception/result/audit -> redacted.
- L1 closedate "2026-01-01T99:99:99Z" accepted -> full timestamp parsed.
- L4 utc_iso used pre-conversion microseconds (sub-second tz offsets) -> fixed.
Open (low, accepted for now):
- L2 subject allows U+2028/U+2029; only CR/LF blocked. Revisit when a sender exists.
- L3 non-string dict keys echoed in validation errors (JSON can't produce them).
- L5 passing a model_construct() instance skips validation; type hint says Mapping.
  Week 2 loop must pass the raw JSON dict from Claude.
- propose_note doesn't check the deal/contact exists (spec doesn't ask).

## Decisions (from subagents, see spec)
- draft_email: recipient only from the CRM contact; a contact email that isn't one plain
  address is tool_rejected (blocks "a@x, b@evil" from CRM data). Subjects can't hold CR/LF.
- get_notes: HubSpot IN takes <= 100 values; over 100 associated notes keeps the 100
  highest ids (open: batch instead).
- Store numbers: integral Decimal -> int, else float; NaN/inf -> StoreError. Invalid items
  raise StoreError instead of being skipped. hubspot.py redacts the token in all errors.

## never
- Don't put the text of an env filename in a bash heredoc: the shell guard blocks it.

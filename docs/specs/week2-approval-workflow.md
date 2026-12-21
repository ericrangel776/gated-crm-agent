# Spec: Week 2 approval workflow

Builds on docs/specs/week1-read-gate-core.md. Branch `feat/week2-approval-workflow`,
stacked on `feat/week1-read-gate-core` (retarget to main after PR #2 merges).

## Goal
A human can list pending proposals, approve or reject each one over HTTP, and an
approved proposal is written to HubSpot exactly once, by code that can only do the
two writes we allow (create a note, patch a deal). Every decision and every write
attempt lands in the audit log. This is what turns week 1's queue into a working gate.

## Decisions (Eric, 2026-12-21)
| Question | Decision |
|---|---|
| Branch base | Stack on week 1 branch now |
| Approved `draft_email` | Mark `executed` with result `{"note": "draft stored for manual send"}`. Nothing is sent or written anywhere. |
| Crash/retry safety | New status `executing`, set by a conditional update before any HTTP write. An item found in `executing` is never re-written; it is marked `failed` for a human. |
| Approver identity | Required `X-Approver` header, no auth, dev-only. Real auth arrives with the dashboard. |
| When writes run | Synchronously inside `POST /approvals/{id}/approve`. No worker or queue. |
| Stale deal update | Re-read the deal; if any proposed key's current value differs from payload `current`, write nothing and mark `failed` (`stale`). |
| Reasons/results | Optional `reason` and `result` fields on Approval, mirrored in audit detail. |

## Out of scope
- Any delete or send path, ever (CLAUDE.md). `draft_email` never leaves the store.
- Real authentication/authorization, the dashboard, CORS.
- The Claude tool loop (week 3), MCP server, infra, evals.
- A background executor or automatic retries. A `failed` item stays failed; the
  agent re-proposes.
- Editing a proposal before approving it (approve exactly what was proposed, or reject).
- Listing statuses other than `pending` (the GSI supports it, but no UI needs it yet).

## Data model changes (`agent/models.py`)
- `ApprovalStatus` adds `"executing"`. Lifecycle:
  `pending -> rejected` (final) · `pending -> approved -> executing -> executed | failed`.
  `draft_email`: `pending -> approved -> executed` (skips `executing`, no HTTP).
- `Approval` adds `reason: str | None = None` (reject reason, or failure reason) and
  `result: dict[str, Any] | None = None` (e.g. `{"note_id": "..."}`, `{"deal_id": "...",
  "written": {...}}`, or the draft note). Both default `None`, so week 1 items still load.
- `EventType` adds `"write_failed"`. `approval_decided` and `write_executed` already exist.
- New request model `DecisionInput` (strict, `extra="forbid"`):
  `expected_version: int >= 1`, `reason: str | None` (max 500 chars, optional for both
  approve and reject; stripped, empty -> None).

## Design

### A. `agent/store.py` — guarded transitions
One private helper does every transition as a conditional `UpdateItem`:

```python
def _transition(self, approval_id: str, *, from_status: ApprovalStatus,
                to_status: ApprovalStatus, expected_version: int,
                set_fields: Mapping[str, Any]) -> Approval:
    # UpdateExpression: SET #s = :to, version = version + 1, <set_fields...>
    # ConditionExpression: attribute_exists(approval_id) AND #s = :from AND version = :v
    # ReturnValues=ALL_NEW -> validated Approval
```

Public methods (all raise `ConflictError` when the condition fails):
- `decide(approval_id, status: Literal["approved","rejected"], decided_by, expected_version, reason=None) -> Approval`
  from `pending`; sets `decided_by`, `decided_at` (utc_iso), `reason`.
- `mark_executing(approval_id, expected_version) -> Approval` from `approved`.
- `mark_executed(approval_id, expected_version, result) -> Approval` from `executing`
  (or from `approved` for `draft_email`, via a `from_status` argument).
- `mark_failed(approval_id, expected_version, reason, result=None) -> Approval` from
  `executing`, or from `approved` only when the stored payload fails re-validation
  (checked before `mark_executing`). The stale check runs after `mark_executing`.

`ConflictError` message must not say "already exists" for updates: add an `op`-aware
message ("DynamoDB decide: condition failed (status or version changed)").
A missing item on update -> condition fails -> callers check `get_approval` first and
return 404, so a ConflictError always means a real race.

Lost replies (added 2026-12-21, verifier F8): botocore resends a request whose reply was lost,
and the resend fails the condition because of our own first attempt. Each transition stores a
token unique to the call (`Approval.transition_id`) and asks DynamoDB to return the item when
the condition fails; the same token means the write was ours, so it succeeds. Inserts have a
ULID in the key, so a stored item equal to the one sent is ours. Status and `decided_by` are
never compared: two identical requests would both win.

### B. `agent/hubspot.py` — `HubSpotWriter`
A separate class, so `CrmReader` and `Policy` stay read-only. It shares the client's
transport, error mapping and token redaction (factor `_send`, `_error`, `_redact` into a
small base or module functions; `_send` method Literal grows `"PATCH"` there only).

```python
class HubSpotWriter:
    def create_note(self, body: str, *, deal_id: str | None, contact_id: str | None,
                    timestamp: str) -> str:            # returns new note id
        # POST /crm/v3/objects/notes
        # {"properties": {"hs_note_body": body, "hs_timestamp": timestamp},
        #  "associations": [{"to": {"id": deal_id}, "types": [{"associationCategory":
        #    "HUBSPOT_DEFINED", "associationTypeId": 214}]}, ...202 for contact]}
    def update_deal(self, deal_id: str, properties: Mapping[str, str]) -> dict[str, str]:
        # PATCH /crm/v3/objects/deals/{deal_id} {"properties": {...}}
```
No other methods. A unit test asserts the public method set is exactly these two, and
that nothing in the repo constructs `HubSpotWriter` except `executor.py` and tests.
`hs_timestamp` is sent explicitly (real HubSpot requires it; the mock defaults it).

### C. `agent/executor.py` — runs one approved item
```python
class Executor:
    def __init__(self, store: Store, reader: CrmReader, writer: HubSpotWriter,
                 clock: Clock = utc_now) -> None: ...
    def run(self, approval: Approval, actor: str) -> Approval:  # status must be approved
```
Flow per tool:
- `draft_email`: `mark_executed(result={"note": "draft stored for manual send"})`. No HTTP.
- `propose_note`: `mark_executing` -> `writer.create_note(...)` -> `mark_executed(result={"note_id": id})`.
- `propose_deal_update`: `mark_executing` -> `reader.get_object("deals", id, properties=keys)`
  -> compare each key with payload `current` (string compare, missing == None) ->
  mismatch: `mark_failed(reason="stale: deal changed since proposal",
  result={"current_now": {...}})`, no PATCH -> match: `writer.update_deal(id, payload["proposed"])`
  (exactly the proposed keys, re-validated with `DealUpdateProperties`) ->
  `mark_executed(result={"deal_id": id, "written": {...}})`.
- Any `HubSpotError` during the write -> `mark_failed(reason=f"hubspot: {category}")`,
  redacted message in `result`. Never retried.
- Payload re-validation: the executor re-parses the stored payload with the week 1 input
  models before writing; a payload that no longer validates -> `failed`, no HTTP.

Audit: `write_executed` (detail: result) or `write_failed` (detail: reason, result),
with `approval_id`, `tool`, `object_ref`, `run_id` = the approval's `run_id`,
`actor` = the approver.

### D. `agent/api.py` — endpoints
Integration tests (tests/integration/test_approval_stack.py) call the compose `agent`
container over real HTTP (uvicorn, dependencies built from its env). Compose gives it a
placeholder `HUBSPOT_TOKEN` that only the mock accepts. (Changed 2026-12-21 from
TestClient once the container had a token: this tests the real wiring.)
Dependencies via FastAPI `Depends` (store, executor built from `Settings`; overridable
in tests).
- `GET /approvals?status=pending&limit=50` -> `{"results": [Approval...]}`. Any other
  status value -> 400. limit 1..100.
- `GET /approvals/{id}` -> Approval or 404.
- `POST /approvals/{id}/approve` body `DecisionInput`, header `X-Approver` ->
  `decide(approved)`, audit `approval_decided`, then `Executor.run`; returns the final
  Approval (200 even when it ends `failed`; the status says what happened).
- `POST /approvals/{id}/reject` same inputs -> `decide(rejected)`, audit, return Approval.
- Errors: missing/blank `X-Approver` -> 400; unknown id -> 404; `ConflictError` -> 409
  with the current Approval in the body so the caller can see who won; invalid body -> 422;
  `StoreError` -> 503. Error bodies never echo the token or raw exception text.
- `X-Approver`: 1..64 chars, printable ASCII, stripped. The module docstring and a log
  line at startup say it is unauthenticated and dev-only.

## Edge cases
| Case | Behavior |
|---|---|
| Two approvers race on one item | One `decide` wins; the other gets 409 + current item. Executor runs once. |
| Approve an already rejected/executed item | 409 (status condition fails). |
| Stale `expected_version` | 409. |
| Unknown approval id | 404, no audit event. |
| Crash after `mark_executing`, before the HTTP write returns | Item stays `executing`. Nothing re-runs it. A human sees it via `GET /approvals/{id}`; recovery is out of scope this week (documented). Re-approving gives 409. |
| HubSpot write succeeds, `mark_executed` fails (store down) | Item stays `executing`, write happened once; 503 to the caller, `write_executed` audit attempted with the result. Never re-written. |
| Deal changed since proposal | `failed` / `stale`, no PATCH. |
| Deal deleted since proposal | Reader 404 -> `failed` / `hubspot: NOT_FOUND`, no PATCH. |
| Note target deal/contact no longer exists | HubSpot 4xx -> `failed`. |
| Stored payload tampered (extra keys, new property) | Re-validation fails -> `failed`, no HTTP. |
| Write outcome unknown: timeout after sending, 5xx, unreadable 2xx (verifier F3) | `failed`, reason says "may have been written: check HubSpot before proposing again", `result.may_have_written` true. |
| `mark_failed` fails (store down) (F2) | Item stays `executing`, `write_failed` audited with `status_update_failed`; 503. |
| Two updates of one deal approved together (F6) | They run one at a time per process; the second is `failed` / stale. |
| `object_ref` does not match the payload target (F7) | `failed` / invalid payload, no HTTP. |
| Malformed pending item (F4) | Skipped and logged by `GET /approvals`; 503 by id. |
| `draft_email` approved | `executed` with the draft note; no HTTP call at all (test asserts zero requests). |
| Reject with no reason | Allowed, `reason` None. |
| CRM text in payload with injection (notes 3038-3040) | Treated as data; written verbatim if a human approved it. Executor never interprets it. |

## Steps
1. Models: `executing` status, `reason`, `result`, `write_failed`, `DecisionInput` + tests
   (week 1 items without the new fields still load).
2. Store `_transition`, `decide`, `mark_*` + unit tests (botocore Stubber) for every
   allowed and refused transition, and the update-specific ConflictError message.
3. `HubSpotWriter` + transport refactor + unit tests (httpx MockTransport): exact request
   bodies, association ids 214/202, redaction, method-set test.
4. `Executor` + unit tests with fakes: each tool path, stale, HubSpot error, tampered
   payload, draft_email makes zero HTTP calls, audit events.
5. API endpoints + unit tests (TestClient, dependency overrides): every status code above.
6. Integration tests on the stack (`tests/integration/test_approval_stack.py`).
7. Verifier pass, fix findings test-first, PR into the week 1 branch / main.

Parallel split if used: A = steps 1-2, B = 3-4, C = 5, each in its own worktree,
with step 1 merged first (shared contract).

## Verification
- Unit check (Stop hook): `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q -m "not integration"` -> all pass.
- Stack: `docker compose up -d --build --wait && uv run python scripts/seed.py && uv run pytest -q -m integration` -> all pass, including:
  - propose_note via `Policy.execute` -> approve over HTTP -> note exists in the mock
    associated to the deal, approval `executed` with `note_id`, `write_executed` in audit.
  - reject -> mock unchanged (compare object before/after), approval `rejected`.
  - propose_deal_update -> change the deal in the mock -> approve -> `failed` / stale,
    deal still has the changed value.
  - two concurrent approves (threads) -> exactly one 200, one 409, exactly one note.
  - draft_email approve -> `executed`, and the mock's notes/deals are unchanged.
- `grep -rn "HubSpotWriter(" agent/ | grep -v -e "agent/executor.py" -e "class HubSpotWriter("` -> no output.
  (Corrected 2026-12-21: the first version also matched the class definition.)

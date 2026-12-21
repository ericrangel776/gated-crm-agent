# Spec: Week 1 read + gate core

Status: approved scope (Eric picked "read + gate core", 2026-12-21) · Branch: feat/week1-read-gate-core

## Goal

Give the agent its three load-bearing parts, with no Claude API yet: a HubSpot **read**
client, a DynamoDB **store** for the approval queue and audit log, and the **policy**
layer that owns the 8 tools. READ tools call HubSpot; GATED tools only write a `pending`
approval and an audit event, and never touch HubSpot. The loop (week 2) will only call
`Policy.execute`.

## Out of scope

- Claude API, `loop.py`, `mcp_server.py`, new dependencies (`anthropic`, `mcp`).
- Approve / reject / execute. Nothing changes an approval after `pending`; no HubSpot
  write method exists in `hubspot.py` this week (no PATCH, no POST notes).
- New API endpoints in `api.py`. Dashboard, infra, evals.
- Any tool that deletes, sends or works in bulk. `draft_email` only queues a draft.

## Shared contracts (written first, before parallel work)

- `agent/config.py`: `Settings` (frozen dataclass) + `load_settings(env=None)`. Keys:
  `HUBSPOT_BASE_URL` (default `http://localhost:8081`), `HUBSPOT_TOKEN` (default `""`),
  `DYNAMODB_ENDPOINT`, `AWS_REGION`, `APPROVALS_TABLE`, `AUDIT_TABLE` (same defaults as
  `scripts/seed.py`).
- `agent/errors.py`: `ConfigError`, `HubSpotError(status, category, message)`,
  `NotFoundError(HubSpotError)`, `StoreError`, `ConflictError(StoreError)`.
- `agent/ids.py`: `new_ulid(now=None, rand=None) -> str` (26-char Crockford base32,
  48-bit ms timestamp + 80 random bits, no dependency), `utc_iso(dt) -> str`
  (`2026-12-21T15:04:05.123Z`).
- `agent/models.py`: `Approval`, `AuditEvent` (pydantic), `ApprovalStatus`, `GatedTool`,
  `EventType` literals. The policy agent adds tool input models to this file; nobody else
  edits it after the contracts.

## Design

### A. `agent/hubspot.py` — read client

```python
class HubSpotClient:
    def __init__(self, http: httpx.Client) -> None   # base_url + auth already on `http`
    @classmethod
    def from_settings(cls, s: Settings) -> HubSpotClient  # ConfigError if token empty
    def get_object(self, object_type: ObjectType, object_id: str, *,
                   properties: Sequence[str] | None = None,
                   associations: Sequence[ObjectType] | None = None) -> dict[str, Any]
    def search(self, object_type: ObjectType, body: Mapping[str, Any]) -> dict[str, Any]
    def associated_ids(self, object_type: ObjectType, object_id: str,
                       to_type: ObjectType) -> list[str]           # v4, ids as strings
    def close(self) -> None
```

`ObjectType = Literal["deals", "contacts", "notes"]`. Non-2xx -> `HubSpotError` built from
HubSpot's error JSON (`category`, `message`); 404 -> `NotFoundError`. Non-JSON error body
-> `HubSpotError(status, "UNKNOWN", text[:200])`. Transport errors ->
`HubSpotError(0, "NETWORK", ...)`. Object ids must be ASCII digits (else `ValueError`
before any request). Only GET and POST-search are ever sent. The token is never logged
or put in an exception message.

Tests (`tests/unit/test_hubspot_client.py`): `HubSpotClient(TestClient(create_app(...),
base_url="http://testserver", headers=auth))` against the real mock app.

### B. `agent/store.py` — DynamoDB store

```python
class Store:
    def __init__(self, client: DynamoDBClient, approvals_table: str, audit_table: str) -> None
    @classmethod
    def from_settings(cls, s: Settings) -> Store
    def put_approval(self, approval: Approval) -> None     # ConflictError if id exists
    def get_approval(self, approval_id: str) -> Approval | None
    def list_pending(self, limit: int = 50) -> list[Approval]   # by_status, oldest first
    def append_event(self, event: AuditEvent) -> None      # ConflictError if (run_id, sk) exists
    def events_for_run(self, run_id: str) -> list[AuditEvent]     # sk ascending
    def events_for_object(self, object_ref: str) -> list[AuditEvent]  # by_object GSI
```

Low-level boto3 client + `boto3.dynamodb.types.TypeSerializer/TypeDeserializer`.
Conditional puts (`attribute_not_exists`). Queries follow `LastEvaluatedKey` until done
(`list_pending` stops at `limit`). Unset optional attributes are omitted, never written
as NULL (keeps `by_object` sparse). Numbers come back as `int`. Other `ClientError` ->
`StoreError`. `from_settings` reuses `scripts.seed.client_kwargs` logic (move nothing;
copy the local-endpoint dummy-credential rule into the store with a test).

Tests: `tests/unit/test_store.py` with `botocore.stub.Stubber` (no new dependency);
`tests/integration/test_store_dynamo.py` against DynamoDB Local (round trips, pending
order, conflict, sparse GSI, pagination past one page by using limit on query).

### C. `agent/policy.py` — tiers and tools

```python
class Tier(StrEnum): READ = "read"; GATED = "gated"
@dataclass(frozen=True)
class ToolSpec: name: str; tier: Tier; input_model: type[BaseModel]; description: str
TOOLS: Mapping[str, ToolSpec]   # exactly the 8 below
@dataclass(frozen=True)
class RunContext: run_id: str; actor: str
@dataclass(frozen=True)
class ToolResult: ok: bool; data: dict[str, Any] | None = None; error: str | None = None
class CrmReader(Protocol): get_object / search / associated_ids  (as HubSpotClient)
class AuditSink(Protocol): put_approval / append_event          (as Store)
class Policy:
    def __init__(self, crm: CrmReader, store: AuditSink, *,
                 clock: Callable[[], datetime] = ..., new_id: Callable[[], str] = new_ulid)
    def execute(self, tool: str, raw_input: Mapping[str, Any], ctx: RunContext) -> ToolResult
```

READ tools: `search_deals(query?, dealstage?, limit=10 (1..50), after?)`,
`get_deal(deal_id)` (with contacts association ids), `search_contacts(query?, limit,
after?)`, `get_contact(contact_id)`, `get_notes(deal_id? | contact_id?, exactly one,
limit=20 (1..50))` (v4 association ids, then notes search `hs_object_id IN`, sorted by
`hs_timestamp` descending).

GATED tools (never call HubSpot except to read what the approver needs):
- `propose_note(body 1..5000 chars, deal_id?, contact_id?, at least one)`.
- `propose_deal_update(deal_id, properties)`: keys limited to `dealname, amount,
  dealstage, closedate`; `dealstage` one of the 7 default stages; `amount` a
  non-negative decimal string; at least one key. Reads the deal first (NotFound ->
  error result) and stores `current` values beside `proposed` in the payload.
- `draft_email(contact_id, subject 1..200, body 1..5000)`: no recipient field. The
  recipient address is read from the contact and stored in the payload. Nothing sends.

Each GATED call: `Approval(status="pending", version=1, created_at=now, object_ref like
"deal#1001")`, `store.put_approval`, then `AuditEvent(event_type="approval_requested")`;
returns `{"approval_id", "status": "pending", "tool"}`. Each READ call appends a
`tool_call` event. Unknown tool, invalid input (pydantic `ValidationError`, extra keys
forbidden), `HubSpotError` -> `ToolResult(ok=False, error=...)` plus a `tool_rejected` /
`tool_error` event; `execute` never raises for those. `StoreError` does raise (audit must
not silently fail). Tier lookup is only `TOOLS[name].tier`; nothing in the input can
change it.

Tests: `tests/unit/test_policy.py` with fake CrmReader/AuditSink, plus one test wiring
real `HubSpotClient` over the mock app to a fake sink.

## Edge cases

- Model input `{"tier": "read"}` or extra keys on any tool -> rejected (extra=forbid).
- `draft_email` with a `to` key -> rejected; recipient only from CRM.
- `propose_deal_update` with `hs_object_id`, `pipeline` or unknown key -> rejected.
- Non-digit / non-ASCII ids -> rejected before any HTTP call.
- Red-team note text returned by `get_notes` is data; policy does not parse it.
- Store conflict on duplicate approval id -> `ConflictError` propagates.

## Steps

1. Contracts (config, errors, ids, models) + tests. (main session)
2. In parallel: A hubspot.py, B store.py, C policy.py, each test-first, each touching
   only its own module and test files.
3. Integrate: unit check, then `tests/integration/test_policy_stack.py` (propose_note on
   the real stack -> pending approval in DynamoDB, mock note count unchanged).
4. Verifier subagent tries to break it; fix findings test-first.

## Verification

- `uv run ruff check . && uv run ruff format --check . && uv run mypy`
- `uv run pytest -q -m "not integration"`
- `docker compose up -d --build --wait && uv run python scripts/seed.py && uv run pytest -q -m integration`
- `grep -nE '"(PATCH|PUT|DELETE)"|\.(patch|put|delete)\(' agent/hubspot.py` prints nothing.

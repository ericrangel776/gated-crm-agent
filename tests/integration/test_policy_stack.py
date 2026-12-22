"""Policy wired to the real HubSpot client and DynamoDB store on the compose stack.

Needs: docker compose up -d --build --wait && uv run python scripts/seed.py
"""

from collections.abc import Iterator
from uuid import uuid4

import httpx
import pytest

from agent.config import load_settings
from agent.hubspot import HubSpotClient
from agent.policy import Policy, RunContext
from agent.store import Store

pytestmark = pytest.mark.integration

SETTINGS = load_settings()  # DynamoDB endpoint and table names; the CRM client is built below
MOCK_URL = "http://localhost:8081"


@pytest.fixture
def crm() -> Iterator[HubSpotClient]:
    http = httpx.Client(
        base_url=MOCK_URL, headers={"Authorization": "Bearer integration"}, timeout=5
    )
    try:
        http.post("/_mock/reset").raise_for_status()
    except httpx.HTTPError as exc:
        pytest.fail(f"mock HubSpot not reachable at {MOCK_URL}: is docker compose up? ({exc})")
    client = HubSpotClient(http)
    yield client
    client.close()


@pytest.fixture
def store() -> Store:
    return Store.from_settings(SETTINGS)


def _note_count(crm: HubSpotClient) -> int:
    page = crm.search("notes", {"limit": 1})
    return int(page["total"])


def test_propose_note_queues_pending_approval_and_leaves_crm_unchanged(crm, store):
    ctx = RunContext(run_id=f"run#{uuid4()}", actor="integration-test")
    before = _note_count(crm)

    result = Policy(crm, store).execute(
        "propose_note", {"deal_id": "1001", "body": "Called Dana, renewal on track."}, ctx
    )

    assert result.ok, result.error
    assert result.data is not None
    approval = store.get_approval(result.data["approval_id"])
    assert approval is not None
    assert approval.status == "pending"
    assert approval.object_ref == "deal#1001"
    assert _note_count(crm) == before
    events = [e.event_type for e in store.events_for_run(ctx.run_id)]
    assert events == ["approval_requested"]


def test_read_tool_returns_deal_and_audits_the_call(crm, store):
    ctx = RunContext(run_id=f"run#{uuid4()}", actor="integration-test")

    result = Policy(crm, store).execute("get_deal", {"deal_id": "1001"}, ctx)

    assert result.ok, result.error
    assert result.data is not None
    assert [e.event_type for e in store.events_for_run(ctx.run_id)] == ["tool_call"]

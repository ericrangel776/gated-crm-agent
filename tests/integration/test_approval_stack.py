"""The approval workflow end to end on the compose stack.

Policy proposes (from the host, like week 1), a human decides over real HTTP against the
compose `agent` container (uvicorn + Store + Executor built from its settings), and the
write lands in the compose mock HubSpot. DynamoDB is the shared seeded tables; every
test uses its own run_id, and the shared queue may hold other tests' items.

Needs: docker compose up -d --build --wait && uv run python scripts/seed.py
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import uuid4

import httpx
import pytest

from agent.config import load_settings
from agent.hubspot import HubSpotClient
from agent.policy import Policy, RunContext
from agent.store import Store

pytestmark = pytest.mark.integration

SETTINGS = load_settings()
MOCK_URL = "http://localhost:8081"
AGENT_URL = "http://localhost:8080"
APPROVER = {"X-Approver": "integration-approver"}


@pytest.fixture
def mock_http() -> Iterator[httpx.Client]:
    http = httpx.Client(
        base_url=MOCK_URL, headers={"Authorization": "Bearer integration"}, timeout=5
    )
    try:
        http.post("/_mock/reset").raise_for_status()
    except httpx.HTTPError as exc:
        pytest.fail(f"mock HubSpot not reachable at {MOCK_URL}: is docker compose up? ({exc})")
    yield http
    http.close()


@pytest.fixture
def crm(mock_http: httpx.Client) -> HubSpotClient:
    return HubSpotClient(mock_http)


@pytest.fixture
def store() -> Store:
    return Store.from_settings(SETTINGS)


@pytest.fixture
def agent() -> Iterator[httpx.Client]:
    http = httpx.Client(base_url=AGENT_URL, timeout=15)
    try:
        http.get("/health").raise_for_status()
    except httpx.HTTPError as exc:
        pytest.fail(f"agent API not reachable at {AGENT_URL}: is docker compose up? ({exc})")
    yield http
    http.close()


@pytest.fixture
def ctx() -> RunContext:
    return RunContext(run_id=f"run#{uuid4()}", actor="integration-agent")


def propose(
    crm: HubSpotClient, store: Store, ctx: RunContext, tool: str, args: dict[str, Any]
) -> str:
    result = Policy(crm, store).execute(tool, args, ctx)
    assert result.ok, result.error
    assert result.data is not None
    return str(result.data["approval_id"])


def decide(
    agent: httpx.Client, approval_id: str, action: str, version: int = 1, **body: Any
) -> httpx.Response:
    return agent.post(
        f"/approvals/{approval_id}/{action}",
        headers=APPROVER,
        json={"expected_version": version, **body},
    )


def note_total(crm: HubSpotClient) -> int:
    return int(crm.search("notes", {"limit": 1})["total"])


def amount(crm: HubSpotClient, deal_id: str = "1001") -> str | None:
    value = crm.get_object("deals", deal_id, properties=["amount"])["properties"].get("amount")
    return None if value is None else str(value)


def events(store: Store, ctx: RunContext) -> list[str]:
    return [e.event_type for e in store.events_for_run(ctx.run_id)]


# ------------------------------------------------------------------ happy paths


def test_approved_note_lands_in_hubspot_once(crm, store, agent, ctx) -> None:
    before = note_total(crm)
    aid = propose(
        crm, store, ctx, "propose_note", {"deal_id": "1001", "body": "Renewal call booked."}
    )
    assert aid in {
        a["approval_id"] for a in agent.get("/approvals", params={"limit": 100}).json()["results"]
    }

    r = decide(agent, aid, "approve", reason="accurate")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "executed"
    assert body["decided_by"] == "integration-approver"
    note_id = body["result"]["note_id"]

    note = crm.get_object("notes", note_id, properties=["hs_note_body"])
    assert note["properties"]["hs_note_body"] == "Renewal call booked."
    assert note_id in crm.associated_ids("deals", "1001", "notes")
    assert note_total(crm) == before + 1
    assert agent.get(f"/approvals/{aid}").json()["status"] == "executed"
    assert events(store, ctx) == ["approval_requested", "approval_decided", "write_executed"]


def test_approved_deal_update_patches_the_deal(crm, store, agent, ctx) -> None:
    aid = propose(
        crm,
        store,
        ctx,
        "propose_deal_update",
        {"deal_id": "1001", "properties": {"amount": "9100.50"}},
    )
    r = decide(agent, aid, "approve")
    assert r.json()["status"] == "executed", r.text
    assert amount(crm) == "9100.50"


# ------------------------------------------------------------------ nothing written


def test_rejected_note_leaves_hubspot_unchanged(crm, store, agent, ctx) -> None:
    before_total = note_total(crm)
    before_deal_notes = crm.associated_ids("deals", "1001", "notes")
    aid = propose(
        crm, store, ctx, "propose_note", {"deal_id": "1001", "body": "Should never appear."}
    )

    r = decide(agent, aid, "reject", reason="wrong deal")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rejected"
    assert r.json()["reason"] == "wrong deal"

    assert note_total(crm) == before_total
    assert crm.associated_ids("deals", "1001", "notes") == before_deal_notes
    assert events(store, ctx) == ["approval_requested", "approval_decided"]


def test_stale_deal_update_fails_and_keeps_the_newer_value(
    crm, store, agent, ctx, mock_http
) -> None:
    aid = propose(
        crm,
        store,
        ctx,
        "propose_deal_update",
        {"deal_id": "1001", "properties": {"amount": "9100.50"}},
    )
    # Someone edits the deal in HubSpot after the proposal.
    mock_http.patch(
        "/crm/v3/objects/deals/1001", json={"properties": {"amount": "7777"}}
    ).raise_for_status()

    r = decide(agent, aid, "approve")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "failed"
    assert r.json()["reason"] == "stale: deal changed since proposal"
    assert amount(crm) == "7777"
    assert events(store, ctx) == ["approval_requested", "approval_decided", "write_failed"]


def test_approved_draft_email_sends_and_writes_nothing(crm, store, agent, ctx) -> None:
    before = note_total(crm)
    contact_before = crm.get_object("contacts", "2001")["properties"]
    aid = propose(
        crm,
        store,
        ctx,
        "draft_email",
        {"contact_id": "2001", "subject": "Renewal", "body": "Hi Dana"},
    )

    r = decide(agent, aid, "approve")
    assert r.json()["status"] == "executed", r.text
    assert r.json()["result"] == {"note": "draft stored for manual send"}
    assert note_total(crm) == before
    assert crm.get_object("contacts", "2001")["properties"] == contact_before


# ------------------------------------------------------------------ races and conflicts


def test_concurrent_approvals_write_exactly_one_note(crm, store, agent, ctx) -> None:
    before = note_total(crm)
    aid = propose(crm, store, ctx, "propose_note", {"deal_id": "1001", "body": "Race me."})

    def attempt(i: int) -> int:
        with httpx.Client(base_url=AGENT_URL, timeout=15) as c:
            return c.post(
                f"/approvals/{aid}/approve",
                headers={"X-Approver": f"approver-{i}"},
                json={"expected_version": 1},
            ).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = sorted(pool.map(attempt, range(8)))

    assert codes == [200] + [409] * 7
    assert note_total(crm) == before + 1
    assert events(store, ctx).count("write_executed") == 1


def test_approve_after_reject_is_409_and_writes_nothing(crm, store, agent, ctx) -> None:
    before = note_total(crm)
    aid = propose(crm, store, ctx, "propose_note", {"deal_id": "1001", "body": "No."})
    assert decide(agent, aid, "reject").status_code == 200
    r = decide(agent, aid, "approve", version=2)
    assert r.status_code == 409
    assert r.json()["approval"]["status"] == "rejected"
    assert note_total(crm) == before


def test_stale_version_is_409(crm, store, agent, ctx) -> None:
    aid = propose(crm, store, ctx, "propose_note", {"deal_id": "1001", "body": "Versioned."})
    r = decide(agent, aid, "approve", version=3)
    assert r.status_code == 409
    assert r.json()["approval"]["version"] == 1
    assert agent.get(f"/approvals/{aid}").json()["status"] == "pending"


def test_missing_approver_is_400_and_item_stays_pending(crm, store, agent, ctx) -> None:
    aid = propose(crm, store, ctx, "propose_note", {"deal_id": "1001", "body": "Who?"})
    r = agent.post(f"/approvals/{aid}/approve", json={"expected_version": 1})
    assert r.status_code == 400
    assert agent.get(f"/approvals/{aid}").json()["status"] == "pending"

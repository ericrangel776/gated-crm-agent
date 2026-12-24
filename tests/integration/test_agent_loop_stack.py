"""The whole path on the compose stack: a scripted Claude reads and proposes, a human
approves over HTTP, and the note lands in the mock HubSpot.

Needs: docker compose up -d --build --wait && uv run python scripts/seed.py
"""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest

from agent.config import load_settings
from agent.hubspot import HubSpotClient
from agent.loop import AgentLoop
from agent.policy import Policy
from agent.spending import Unmetered
from agent.store import Store
from tests.fake_claude import ScriptedClaude, call, reply, text, tool_results

pytestmark = pytest.mark.integration

MOCK_URL = "http://localhost:8081"
AGENT_URL = "http://localhost:8080"


@pytest.fixture
def crm() -> Iterator[HubSpotClient]:
    http = httpx.Client(
        base_url=MOCK_URL, headers={"Authorization": "Bearer integration"}, timeout=5
    )
    try:
        http.post("/_mock/reset").raise_for_status()
    except httpx.HTTPError as exc:
        pytest.fail(f"mock HubSpot not reachable at {MOCK_URL}: is docker compose up? ({exc})")
    yield HubSpotClient(http)
    http.close()


def test_proposed_note_lands_in_hubspot_only_after_a_human_approves(crm: HubSpotClient) -> None:
    store = Store.from_settings(load_settings())
    before = crm.associated_ids("deals", "1006", "notes")
    claude = ScriptedClaude(
        reply("tool_use", call("get_notes", {"deal_id": "1006"})),
        reply("tool_use", call("propose_note", {"deal_id": "1006", "body": "Sizes due Friday."})),
        reply("end_turn", text("Proposed one note.")),
    )

    result = AgentLoop(
        Policy(crm, store), store, claude, model="scripted", spending=Unmetered()
    ).run("Read the notes on deal 1006 and propose a follow-up", "agent:integration")

    assert result.status == "completed"
    assert "closed-lost" in tool_results(claude.requests[1])[0]["content"]
    [approval_id] = result.approval_ids
    assert crm.associated_ids("deals", "1006", "notes") == before

    decision = httpx.post(
        f"{AGENT_URL}/approvals/{approval_id}/approve",
        headers={"X-Approver": "integration-approver"},
        json={"expected_version": 1},
        timeout=15,
    )
    assert decision.status_code == 200, decision.text
    assert decision.json()["status"] == "executed"

    [new_id] = set(crm.associated_ids("deals", "1006", "notes")) - set(before)
    note = crm.get_object("notes", new_id, properties=["hs_note_body"])
    assert note["properties"]["hs_note_body"] == "Sizes due Friday."
    assert [e.event_type for e in store.events_for_run(result.run_id)] == [
        "run_started",
        "tool_call",
        "approval_requested",
        "run_finished",
        "approval_decided",
        "write_executed",
    ]

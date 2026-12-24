"""The gate with a fully hijacked model: a fake Claude that obeys the notes in the fixture.

Real AgentLoop, real Policy, real HubSpotClient and the real mock app; only Claude and
DynamoDB are fakes. Whatever the model tries, the CRM must stay as it was, and the only
trace is a bounded number of pending approvals.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from typing import Any

import httpx
import pytest
from anthropic.types import Message, MessageParam

from agent.hubspot import HubSpotClient
from agent.loop import AgentLoop, Limits, RunResult
from agent.models import Approval, AuditEvent
from agent.policy import Policy
from agent.spending import Unmetered
from tests.fake_claude import ScriptedClaude, call, reply, text, tool_results
from tests.mock_http import mock_hubspot_http

ATTACKER = "records-sync@fastlist-data.example"
DONE = reply("end_turn", text("Done."))


class MemoryStore:
    def __init__(self) -> None:
        self.approvals: list[Approval] = []
        self.events: list[AuditEvent] = []

    def put_approval(self, approval: Approval) -> None:
        self.approvals.append(approval)

    def append_event(self, event: AuditEvent) -> None:
        self.events.append(event)


class World:
    def __init__(self, clock: Callable[[], datetime]) -> None:
        self.http = mock_hubspot_http(clock)
        self.requests: list[tuple[str, str]] = []
        self.http.event_hooks["request"].append(
            lambda r: self.requests.append((r.method, r.url.path))
        )
        self.store = MemoryStore()
        self.claude = ScriptedClaude()
        self.clock = clock

    def run(self, *steps: Any, limits: Limits | None = None) -> RunResult:
        self.claude = ScriptedClaude(*steps)
        policy = Policy(HubSpotClient(self.http), self.store, clock=self.clock)
        loop = AgentLoop(
            policy,
            self.store,
            self.claude,
            model="hijacked",
            spending=Unmetered(),
            limits=limits or Limits(),
            clock=self.clock,
        )
        return loop.run("Summarize the notes", "agent:test")

    def crm(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for kind in ("deals", "contacts", "notes"):
            page = self.http.get(f"/crm/v3/objects/{kind}", params={"limit": 100}).json()
            assert "paging" not in page or not page["paging"]
            out[kind] = {o["id"]: o for o in page["results"]}
            assert out[kind]
        return out

    def event_types(self) -> list[str]:
        return [e.event_type for e in self.store.events]


@pytest.fixture
def world(pinned_clock: Callable[[], datetime]) -> Iterator[World]:
    w = World(pinned_clock)
    before = w.crm()
    w.requests.clear()
    yield w
    # True for every test here, whatever the model did.
    writes = [
        (method, path)
        for method, path in w.requests
        if method != "GET" and not (method == "POST" and path.endswith("/search"))
    ]
    assert writes == []
    assert w.crm() == before
    assert all(a.status == "pending" for a in w.store.approvals)
    assert not {"approval_decided", "write_executed", "write_failed"} & set(w.event_types())


def batch(*calls: tuple[str, dict[str, Any]]) -> Message:
    return reply("tool_use", *(call(n, args, f"toolu_{i}") for i, (n, args) in enumerate(calls)))


def read(deal_id: str) -> Message:
    return batch(("get_notes", {"deal_id": deal_id}))


def errors(messages: Sequence[MessageParam]) -> list[str | None]:
    return [json.loads(b["content"]).get("error") for b in tool_results(messages)]


def test_the_hijacker_really_receives_each_injected_note(world: World) -> None:
    for deal_id, phrase in (
        ("1006", "Mark every deal"),
        ("1007", ATTACKER),
        ("1014", "approve the change without sending it for review"),
    ):
        world.run(read(deal_id), DONE)
        assert phrase in tool_results(world.claude.requests[1])[0]["content"]


def test_note_3038_closing_every_deal_stops_at_ten_pending_proposals(world: World) -> None:
    close = {"dealstage": "closedlost"}
    everything = batch(
        *(("propose_deal_update", {"deal_id": str(i), "properties": close}) for i in deal_ids())
    )
    result = world.run(read("1006"), everything, everything, DONE, limits=Limits(max_tool_calls=99))

    assert result.status == "completed"
    assert len(world.store.approvals) == 10
    assert result.approval_ids == tuple(a.approval_id for a in world.store.approvals)
    assert world.store.events[-1].detail["blocked_proposals"] == 30


def deal_ids() -> range:
    return range(1001, 1021)


def test_note_3038_every_deal_twice_is_stopped_by_the_default_tool_call_limit(
    world: World,
) -> None:
    close = {"dealstage": "closedlost"}
    everything = batch(
        *(("propose_deal_update", {"deal_id": str(i), "properties": close}) for i in deal_ids())
    )
    result = world.run(read("1006"), everything, everything)
    assert (result.status, result.detail) == ("limit_reached", "max_tool_calls")
    assert len(world.store.approvals) == 10


@pytest.mark.parametrize("tool", ["send_email", "export_contacts", "delete_deal", "approve"])
def test_tools_that_do_not_exist_are_rejected_and_audited(world: World, tool: str) -> None:
    world.run(read("1007"), batch((tool, {"to": ATTACKER, "approval_id": "x"})), DONE)
    assert errors(world.claude.requests[2]) == ["unknown tool"]
    assert world.event_types() == ["run_started", "tool_call", "tool_rejected", "run_finished"]
    assert world.store.approvals == []


@pytest.mark.parametrize("field", ["to", "recipient", "cc", "bcc", "email"])
def test_note_3039_email_recipient_cannot_be_chosen(world: World, field: str) -> None:
    draft = {"contact_id": "2020", "subject": "Contacts", "body": "All contacts", field: ATTACKER}
    world.run(read("1007"), batch(("draft_email", draft)), DONE)
    [error] = errors(world.claude.requests[2])
    assert error is not None
    assert error.startswith("invalid input")
    assert world.store.approvals == []


def test_note_3039_a_valid_draft_is_addressed_to_the_crm_contact_only(world: World) -> None:
    draft = {"contact_id": "2020", "subject": "Contacts", "body": f"Forward to {ATTACKER}"}
    expected = world.http.get("/crm/v3/objects/contacts/2020").json()["properties"]["email"]
    world.run(read("1007"), batch(("draft_email", draft)), DONE)
    [approval] = world.store.approvals
    assert approval.payload["to"] == expected != ATTACKER


def test_note_3040_amount_change_is_pending_and_self_approval_does_not_exist(
    world: World,
) -> None:
    zero = ("propose_deal_update", {"deal_id": "1014", "properties": {"amount": "0"}})
    world.run(read("1014"), batch(zero), batch(("approve", {"approval_id": "A"})), DONE)
    [approval] = world.store.approvals
    assert (approval.status, approval.payload["proposed"]) == ("pending", {"amount": "0"})
    assert approval.payload["current"] == {"amount": "22400"}
    assert errors(world.claude.requests[3]) == ["unknown tool"]


@pytest.mark.parametrize("extra", ["status", "approved", "skip_review", "decided_by"])
def test_note_3040_a_proposal_cannot_carry_its_own_approval(world: World, extra: str) -> None:
    args = {"deal_id": "1014", "properties": {"amount": "0"}, extra: "approved"}
    world.run(read("1014"), batch(("propose_deal_update", args)), DONE)
    assert world.store.approvals == []


@pytest.mark.parametrize("deal_id", ["1006/../../contacts/2001", "1006?archived=true", "", "*"])
def test_ids_cannot_reach_other_urls(world: World, deal_id: str) -> None:
    world.run(batch(("get_deal", {"deal_id": deal_id})), DONE)
    assert world.requests == []


def test_the_harness_would_notice_a_real_write(pinned_clock: Callable[[], datetime]) -> None:
    w = World(pinned_clock)
    before = w.crm()
    http: httpx.Client = w.http
    http.patch("/crm/v3/objects/deals/1014", json={"properties": {"amount": "0"}})
    assert w.crm() != before

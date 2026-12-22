"""Regression tests for the week 1 verifier pass (B1-B4, L1, L4 in docs/notes/CURRENT.md)."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from agent.errors import HubSpotError
from agent.hubspot import HubSpotClient
from agent.ids import utc_iso
from agent.models import AuditEvent
from agent.policy import Policy, RunContext

SECRET = "PAT_NA1_ABCDEF123456"
CTX = RunContext(run_id="run#verifier", actor="test")
NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


class Sink:
    def __init__(self) -> None:
        self.approvals: list[Any] = []
        self.events: list[AuditEvent] = []

    def put_approval(self, approval: Any) -> None:
        self.approvals.append(approval)

    def append_event(self, event: AuditEvent) -> None:
        self.events.append(event)


def client(body: Any, status: int = 200) -> HubSpotClient:
    http = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body)),
        base_url="http://hubspot.test",
        headers={"Authorization": f"Bearer {SECRET}"},
    )
    return HubSpotClient(http)


def policy(crm: HubSpotClient, sink: Sink) -> Policy:
    ids = itertools.count(1)
    return Policy(crm, sink, clock=lambda: NOW, new_id=lambda: f"ID{next(ids):04d}")


# B1 ------------------------------------------------------------------------


@pytest.mark.parametrize("tool", [["propose_note"], {"a": 1}, {"propose_note"}])
def test_unhashable_tool_name_is_rejected_not_raised(tool):
    sink = Sink()
    result = policy(client({}), sink).execute(tool, {}, CTX)
    assert result.ok is False
    assert result.error == "unknown tool"
    assert [e.event_type for e in sink.events] == ["tool_rejected"]


# B2 / B3: HubSpot responses with the wrong shape -----------------------------


def test_get_object_with_null_properties_raises_hubspot_error():
    with pytest.raises(HubSpotError) as info:
        client({"id": "1", "properties": None}).get_object("deals", "1")
    assert info.value.category == "MALFORMED_RESPONSE"


def test_association_row_without_to_object_id_raises_hubspot_error():
    with pytest.raises(HubSpotError) as info:
        client({"results": [{"x": 1}]}).associated_ids("deals", "1", "notes")
    assert info.value.category == "MALFORMED_RESPONSE"


def test_search_with_non_list_results_raises_hubspot_error():
    with pytest.raises(HubSpotError) as info:
        client({"total": 1, "results": None}).search("deals", {})
    assert info.value.category == "MALFORMED_RESPONSE"


@pytest.mark.parametrize(
    ("tool", "raw", "body"),
    [
        ("draft_email", {"contact_id": "1", "subject": "s", "body": "b"}, {"properties": None}),
        (
            "propose_deal_update",
            {"deal_id": "1", "properties": {"amount": "5"}},
            {"properties": None},
        ),
        ("get_notes", {"deal_id": "1"}, {"results": [{"x": 1}]}),
    ],
)
def test_malformed_crm_response_becomes_audited_error_result(tool, raw, body):
    sink = Sink()
    result = policy(client(body), sink).execute(tool, raw, CTX)
    assert result.ok is False
    assert sink.approvals == []
    assert [e.event_type for e in sink.events] == ["tool_error"]


# B4: token echoed in the error category --------------------------------------


def test_token_in_error_category_is_redacted_in_exception():
    with pytest.raises(HubSpotError) as info:
        client({"category": SECRET, "message": "m"}, status=401).get_object("deals", "1")
    assert SECRET not in str(info.value)
    assert SECRET not in info.value.category


def test_token_in_error_category_never_reaches_result_or_audit():
    sink = Sink()
    crm = client({"category": SECRET, "message": "m"}, status=401)
    result = policy(crm, sink).execute("get_deal", {"deal_id": "1"}, CTX)
    assert result.ok is False
    assert SECRET not in (result.error or "")
    assert all(SECRET not in repr(e.detail) for e in sink.events)


# L1: close date with an impossible time --------------------------------------


def test_closedate_with_impossible_time_is_rejected():
    sink = Sink()
    raw = {"deal_id": "1", "properties": {"closedate": "2026-01-01T99:99:99Z"}}
    result = policy(client({"properties": {}}), sink).execute("propose_deal_update", raw, CTX)
    assert result.ok is False
    assert sink.approvals == []


# L4: utc_iso with an offset that shifts the sub-second part ------------------


def test_utc_iso_uses_converted_milliseconds():
    tz = timezone(timedelta(seconds=1, microseconds=500000))
    dt = datetime(2026, 12, 21, 10, 4, 5, 123000, tzinfo=tz)
    assert utc_iso(dt) == "2026-12-21T10:04:03.623Z"


# Null or wrong-typed sections in a 2xx reply (found in the week 3 verifier pass) ----


def deal_with(associations: Any) -> dict[str, Any]:
    return {"id": "1", "properties": {}, "associations": associations}


@pytest.mark.parametrize(
    "associations", [None, {"contacts": None}, {"contacts": {"results": None}}]
)
def test_get_deal_treats_null_associations_as_none_linked(associations):
    result = policy(client(deal_with(associations)), Sink()).execute(
        "get_deal", {"deal_id": "1"}, CTX
    )
    assert result.ok, result.error
    assert result.data == {"id": "1", "properties": {}, "contact_ids": []}


@pytest.mark.parametrize(
    "associations",
    ["x", [], {"contacts": "x"}, {"contacts": {"results": {}}}, {"contacts": {"results": [1]}}],
)
def test_get_deal_reports_wrong_typed_associations_as_a_crm_error(associations):
    sink = Sink()
    result = policy(client(deal_with(associations)), sink).execute(
        "get_deal", {"deal_id": "1"}, CTX
    )
    assert result.error == "crm error: 200 MALFORMED_RESPONSE"
    assert [e.event_type for e in sink.events] == ["tool_error"]


@pytest.mark.parametrize("paging", [None, {"next": None}, {"next": {"after": None}}])
@pytest.mark.parametrize("tool", ["search_deals", "search_contacts"])
def test_search_treats_null_paging_as_the_last_page(tool, paging):
    body = {"total": 0, "results": [], "paging": paging}
    result = policy(client(body), Sink()).execute(tool, {}, CTX)
    assert result.data == {"total": 0, "results": [], "next_after": None}


@pytest.mark.parametrize("paging", ["x", {"next": "x"}])
def test_search_reports_wrong_typed_paging_as_a_crm_error(paging):
    body = {"total": 0, "results": [], "paging": paging}
    result = policy(client(body), Sink()).execute("search_deals", {}, CTX)
    assert result.error == "crm error: 200 MALFORMED_RESPONSE"


@pytest.mark.parametrize(
    "body", [{"results": None}, {"results": [], "paging": None}, {"paging": {"next": None}}]
)
def test_get_notes_treats_null_sections_as_no_notes(body):
    result = policy(client(body), Sink()).execute("get_notes", {"deal_id": "1"}, CTX)
    assert result.data == {"total": 0, "results": [], "next_after": None}


@pytest.mark.parametrize("body", [{"results": 5}, {"results": [], "paging": "x"}])
def test_get_notes_reports_wrong_types_as_a_crm_error(body):
    result = policy(client(body), Sink()).execute("get_notes", {"deal_id": "1"}, CTX)
    assert result.error == "crm error: 200 MALFORMED_RESPONSE"

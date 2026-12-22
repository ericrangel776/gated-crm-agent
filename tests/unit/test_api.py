"""agent/api.py approval endpoints, through TestClient with dependency overrides.

ApiStore extends the executor tests' FakeStore (same status/version guards) with the
reads and `decide` the API needs; a real Executor runs over it with fake HubSpot.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from agent import api
from agent.errors import ConfigError, ConflictError, HubSpotError, StoreError
from agent.executor import Executor
from agent.models import Approval
from tests.unit.test_executor import NOW, FakeReader, FakeStore, FakeWriter

AID = "01JFX3APPROVAL000000000000"
SECRET_TEXT = "botocore detail with endpoint http://10.0.0.5:8000"


class ApiStore(FakeStore):
    def __init__(self, calls: list[tuple[Any, ...]]) -> None:
        super().__init__(calls)
        self.read_error: Exception | None = None

    def get_approval(self, approval_id: str) -> Approval | None:
        if self.read_error is not None:
            raise self.read_error
        return self.items.get(approval_id)

    def list_pending(self, limit: int = 50) -> list[Approval]:
        self.calls.append(("store", "list_pending", limit))
        if self.read_error is not None:
            raise self.read_error
        pending = [a for a in self.items.values() if a.status == "pending"]
        return sorted(pending, key=lambda a: a.created_at)[:limit]

    def decide(
        self,
        approval_id: str,
        status: str,
        decided_by: str,
        expected_version: int,
        reason: str | None = None,
        *,
        now: datetime | None = None,
    ) -> Approval:
        return self._move(
            "decide",
            approval_id,
            expected_version,
            {"pending"},
            status=status,
            decided_by=decided_by,
            decided_at="2026-12-21T16:00:00.250Z",
            reason=reason,
        )


class Rig:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.store = ApiStore(self.calls)
        self.reader = FakeReader(self.calls, {"1001": {"amount": "8400"}})
        self.writer = FakeWriter(self.calls)
        self.executor = Executor(self.store, self.reader, self.writer, clock=lambda: NOW)
        self.executor_error: Exception | None = None

    def get_executor(self) -> Executor:
        if self.executor_error is not None:
            raise self.executor_error
        return self.executor

    def writes(self) -> list[tuple[Any, ...]]:
        return [c for c in self.calls if c[0] == "write"]

    def event_types(self) -> list[str]:
        return [e.event_type for e in self.store.events]


@pytest.fixture
def rig() -> Iterator[Rig]:
    r = Rig()
    api.app.dependency_overrides[api.get_store] = lambda: r.store
    api.app.dependency_overrides[api.get_executor] = r.get_executor
    try:
        yield r
    finally:
        api.app.dependency_overrides.clear()


@pytest.fixture
def client(rig: Rig) -> TestClient:
    return TestClient(api.app, raise_server_exceptions=False)


def pending(
    tool: str = "propose_note",
    payload: dict[str, Any] | None = None,
    approval_id: str = AID,
    created_at: str = "2026-12-21T15:04:05.123Z",
) -> Approval:
    defaults = {
        "propose_note": ({"body": "hi", "deal_id": "1001"}, "deal#1001"),
        "propose_deal_update": (
            {"deal_id": "1001", "proposed": {"amount": "9100.50"}, "current": {"amount": "8400"}},
            "deal#1001",
        ),
        "draft_email": (
            {"contact_id": "2001", "to": "a@b.co", "subject": "Hi", "body": "Hello"},
            "contact#2001",
        ),
    }
    default_payload, ref = defaults[tool]
    return Approval(
        approval_id=approval_id,
        status="pending",
        created_at=created_at,
        tool=tool,
        payload=payload or default_payload,
        object_ref=ref,
        run_id="run#01JFX2",
        requested_by="agent",
    )


def approver_header(approver: str | bytes | None) -> dict[bytes, bytes]:
    if approver is None:
        return {}
    return {b"X-Approver": approver if isinstance(approver, bytes) else approver.encode("ascii")}


def approve(
    client: TestClient, body: Any = None, approver: str | bytes | None = "eric", aid: str = AID
):
    headers = approver_header(approver)
    return client.post(
        f"/approvals/{aid}/approve",
        json={"expected_version": 1} if body is None else body,
        headers=headers,
    )


def reject(
    client: TestClient, body: Any = None, approver: str | bytes | None = "eric", aid: str = AID
):
    headers = approver_header(approver)
    return client.post(
        f"/approvals/{aid}/reject",
        json={"expected_version": 1} if body is None else body,
        headers=headers,
    )


# ------------------------------------------------------------------ GET /approvals


def test_list_returns_pending_oldest_first(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending(approval_id="B", created_at="2026-12-21T12:00:00.000Z"))
    rig.store.add(pending(approval_id="A", created_at="2026-12-21T09:00:00.000Z"))
    rig.store.add(pending(approval_id="C").model_copy(update={"status": "rejected"}))
    r = client.get("/approvals")
    assert r.status_code == 200
    assert [a["approval_id"] for a in r.json()["results"]] == ["A", "B"]


def test_list_passes_limit(rig: Rig, client: TestClient) -> None:
    assert client.get("/approvals", params={"status": "pending", "limit": 7}).status_code == 200
    assert ("store", "list_pending", 7) in rig.calls


@pytest.mark.parametrize("status", ["approved", "executed", "failed", "all", ""])
def test_list_only_supports_pending(client: TestClient, status: str) -> None:
    r = client.get("/approvals", params={"status": status})
    assert r.status_code == 400


@pytest.mark.parametrize("limit", [0, 101, -1, "x"])
def test_list_limit_bounds(client: TestClient, limit: Any) -> None:
    assert client.get("/approvals", params={"limit": limit}).status_code == 422


def test_list_store_down_is_503_without_details(rig: Rig, client: TestClient) -> None:
    rig.store.read_error = StoreError(SECRET_TEXT)
    r = client.get("/approvals")
    assert r.status_code == 503
    assert SECRET_TEXT not in r.text


# ------------------------------------------------------------------ GET /approvals/{id}


def test_get_one(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    r = client.get(f"/approvals/{AID}")
    assert r.status_code == 200
    assert r.json()["approval_id"] == AID
    assert r.json()["status"] == "pending"
    assert r.json()["version"] == 1


def test_get_missing_is_404(client: TestClient) -> None:
    assert client.get("/approvals/nope").status_code == 404


@pytest.mark.parametrize("aid", ["a" * 65, "bad id", "x;y", "%00"])
def test_get_odd_id_is_404_without_store_call(rig: Rig, client: TestClient, aid: str) -> None:
    rig.store.read_error = AssertionError("store must not be called")
    assert client.get(f"/approvals/{aid}").status_code == 404


# ------------------------------------------------------------------ approve


def test_approve_note_decides_executes_and_audits(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    r = approve(client, {"expected_version": 1, "reason": "looks right"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "executed"
    assert body["decided_by"] == "eric"
    assert body["reason"] == "looks right"
    assert body["result"] == {"note_id": "4001"}
    assert len(rig.writes()) == 1
    assert rig.event_types() == ["approval_decided", "write_executed"]
    decided = rig.store.events[0]
    assert decided.actor == "eric"
    assert decided.approval_id == AID
    assert decided.run_id == "run#01JFX2"
    assert decided.object_ref == "deal#1001"
    assert decided.tool == "propose_note"
    assert decided.detail == {"decision": "approved", "reason": "looks right", "version": 2}


def test_approver_header_is_stripped(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    assert approve(client, approver="  eric  ").json()["decided_by"] == "eric"


@pytest.mark.parametrize("approver", [None, "", "   ", "a" * 65, "eric\tx", "érik".encode()])
def test_bad_approver_header_is_400_and_nothing_happens(
    rig: Rig, client: TestClient, approver: str | bytes | None
) -> None:
    rig.store.add(pending())
    assert approve(client, approver=approver).status_code == 400
    assert reject(client, approver=approver).status_code == 400
    assert rig.store.items[AID].status == "pending"
    assert rig.store.events == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"expected_version": True},
        {"expected_version": "1"},
        {"expected_version": 0},
        {"expected_version": 1, "decided_by": "mallory"},
        {"expected_version": 1, "reason": "x" * 501},
        [1],
    ],
)
def test_bad_body_is_422_and_nothing_happens(rig: Rig, client: TestClient, body: Any) -> None:
    rig.store.add(pending())
    assert approve(client, body).status_code == 422
    assert reject(client, body).status_code == 422
    assert rig.store.items[AID].status == "pending"
    assert rig.store.events == []


def test_approve_unknown_is_404_without_events(rig: Rig, client: TestClient) -> None:
    assert approve(client).status_code == 404
    assert rig.store.events == []


def test_stale_version_is_409_with_current_item(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    r = approve(client, {"expected_version": 5})
    assert r.status_code == 409
    assert r.json()["approval"]["status"] == "pending"
    assert r.json()["approval"]["version"] == 1
    assert rig.writes() == []
    assert rig.store.events == []


def test_second_approve_is_409_and_writes_once(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    assert approve(client).status_code == 200
    r = approve(client)
    assert r.status_code == 409
    assert r.json()["approval"]["status"] == "executed"
    assert len(rig.writes()) == 1


def test_approve_after_reject_is_409(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    assert reject(client).status_code == 200
    assert approve(client, {"expected_version": 2}).status_code == 409
    assert rig.writes() == []


def test_failed_execution_is_still_200_with_failed_status(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    rig.writer.error = HubSpotError(400, "VALIDATION_ERROR", "nope")
    r = approve(client)
    assert r.status_code == 200
    assert r.json()["status"] == "failed"
    assert r.json()["reason"] == "hubspot: VALIDATION_ERROR"


def test_stale_deal_update_reports_failed(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending("propose_deal_update"))
    rig.reader.deals["1001"]["amount"] = "9999"
    r = approve(client)
    assert r.json()["status"] == "failed"
    assert r.json()["reason"] == "stale: deal changed since proposal"
    assert rig.writes() == []


def test_draft_email_approve_executes_without_crm_calls(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending("draft_email"))
    r = approve(client)
    assert r.json()["status"] == "executed"
    assert r.json()["result"] == {"note": "draft stored for manual send"}
    assert [c for c in rig.calls if c[0] in {"read", "write"}] == []


def test_executor_conflict_is_409(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    rig.store.fail_on["mark_executing"] = ConflictError("DynamoDB mark_executing: condition failed")
    r = approve(client)
    assert r.status_code == 409
    assert r.json()["approval"]["status"] == "approved"
    assert rig.writes() == []


def test_store_down_after_write_is_503(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    rig.store.fail_on["mark_executed"] = StoreError(SECRET_TEXT)
    r = approve(client)
    assert r.status_code == 503
    assert SECRET_TEXT not in r.text
    assert len(rig.writes()) == 1


def test_no_write_when_the_decision_cannot_be_audited(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    rig.store.fail_on["append_event"] = StoreError(SECRET_TEXT)
    r = approve(client)
    assert r.status_code == 503
    assert rig.writes() == []
    assert rig.store.items[AID].status == "approved"


def test_unconfigured_executor_is_503_and_nothing_is_decided(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    rig.executor_error = ConfigError("HUBSPOT_TOKEN is not set")
    r = approve(client)
    assert r.status_code == 503
    assert rig.store.items[AID].status == "pending"
    assert rig.store.events == []


# ------------------------------------------------------------------ reject


def test_reject_records_reason_and_never_touches_hubspot(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    rig.executor_error = AssertionError("reject must not build an executor")
    r = reject(client, {"expected_version": 1, "reason": "  wrong deal  "})
    assert r.status_code == 200
    assert r.json()["status"] == "rejected"
    assert r.json()["reason"] == "wrong deal"
    assert r.json()["decided_by"] == "eric"
    assert [c for c in rig.calls if c[0] in {"read", "write"}] == []
    assert rig.event_types() == ["approval_decided"]
    assert rig.store.events[0].detail == {
        "decision": "rejected",
        "reason": "wrong deal",
        "version": 2,
    }


def test_reject_twice_is_409(rig: Rig, client: TestClient) -> None:
    rig.store.add(pending())
    assert reject(client).status_code == 200
    assert reject(client).status_code == 409


def test_reject_unknown_is_404(client: TestClient) -> None:
    assert reject(client).status_code == 404


# ------------------------------------------------------------------ surface


def test_routes_are_exactly_health_and_the_four_approval_endpoints() -> None:
    # Every APIRoute (FastAPI's own /docs and /openapi.json are plain Starlette routes).
    routes = {
        (method, route.path)
        for route in api.app.routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
    }
    assert routes == {
        ("GET", "/health"),
        ("GET", "/approvals"),
        ("GET", "/approvals/{approval_id}"),
        ("POST", "/approvals/{approval_id}/approve"),
        ("POST", "/approvals/{approval_id}/reject"),
    }


def test_no_route_can_delete_or_edit() -> None:
    methods = {m for r in api.app.routes for m in (getattr(r, "methods", None) or ())}
    assert not methods & {"DELETE", "PUT", "PATCH"}

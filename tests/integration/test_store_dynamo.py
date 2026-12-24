"""agent/store.py against DynamoDB Local.

Needs: docker compose up -d --build --wait && uv run python scripts/seed.py

Keyed tests use the shared seeded tables with uuid4 ids, so reruns never collide.
list_pending reads a whole GSI partition, which other tests (e.g. the compose smoke
test) also write to, so those tests run on a fresh table pair created here from the
seed specs and deleted afterwards.
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from agent import api
from agent import store as store_mod
from agent.config import load_settings
from agent.errors import ConflictError
from agent.executor import Executor
from agent.models import Approval, AuditEvent
from agent.store import Store
from scripts.seed import approvals_table_spec, audit_table_spec
from tests.unit.test_executor import FakeReader, FakeWriter

pytestmark = pytest.mark.integration

SETTINGS = load_settings()


def _uid() -> str:
    return uuid4().hex


def _approval(created_at: str, run_id: str, **over: Any) -> Approval:
    data: dict[str, Any] = {
        "approval_id": f"it-{_uid()}",
        "status": "pending",
        "created_at": created_at,
        "tool": "propose_deal_update",
        "payload": {"deal_id": "1001", "properties": {"amount": 1250.5, "count": 3}},
        "object_ref": "deal#1001",
        "run_id": run_id,
        "requested_by": "agent",
    }
    data.update(over)
    return Approval(**data)


def _event(run_id: str, ts: str, object_ref: str | None) -> AuditEvent:
    return AuditEvent(
        run_id=run_id,
        sk=AuditEvent.make_sk(ts, _uid()),
        event_type="tool_call",
        actor="agent",
        tool="get_deal",
        object_ref=object_ref,
        detail={"n": 1, "ratio": 0.25},
    )


@pytest.fixture(scope="module")
def store() -> Store:
    s = Store.from_settings(SETTINGS)
    try:
        s._client.describe_table(TableName=SETTINGS.approvals_table)
        s._client.describe_table(TableName=SETTINGS.audit_table)
    except Exception as exc:
        pytest.fail(
            f"DynamoDB tables not ready at {SETTINGS.dynamodb_endpoint}: "
            f"run docker compose up and scripts/seed.py ({type(exc).__name__})"
        )
    return s


@pytest.fixture(scope="module")
def fresh_store(store: Store) -> Iterator[Store]:
    """A Store on a new, empty table pair (same key design as seed.py)."""
    suffix = _uid()[:12]
    settings = replace(
        SETTINGS, approvals_table=f"approvals-it-{suffix}", audit_table=f"audit-it-{suffix}"
    )
    client: Any = store._client
    for spec in (
        approvals_table_spec(settings.approvals_table),
        audit_table_spec(settings.audit_table),
    ):
        client.create_table(**spec)
        client.get_waiter("table_exists").wait(TableName=spec["TableName"])
    try:
        yield Store.from_settings(settings)
    finally:
        for name in (settings.approvals_table, settings.audit_table):
            client.delete_table(TableName=name)


def test_put_get_round_trip_keeps_types(store: Store) -> None:
    approval = _approval("2026-12-21T10:00:00.000Z", f"run#{_uid()}")
    store.put_approval(approval)
    got = store.get_approval(approval.approval_id)
    assert got == approval
    assert got is not None
    assert type(got.version) is int
    assert type(got.payload["properties"]["count"]) is int
    assert type(got.payload["properties"]["amount"]) is float


def test_get_missing_approval_returns_none(store: Store) -> None:
    assert store.get_approval(f"it-missing-{_uid()}") is None


def test_duplicate_approval_id_raises_conflict_and_keeps_first(store: Store) -> None:
    first = _approval("2026-12-21T10:00:00.000Z", f"run#{_uid()}")
    store.put_approval(first)
    with pytest.raises(ConflictError):
        store.put_approval(first.model_copy(update={"requested_by": "intruder"}))
    assert store.get_approval(first.approval_id) == first


def test_list_pending_is_oldest_first_and_skips_other_statuses(fresh_store: Store) -> None:
    run_id = f"run#{_uid()}"
    newest = _approval("2026-12-21T12:00:00.000Z", run_id)
    oldest = _approval("2026-12-21T09:00:00.000Z", run_id)
    middle = _approval("2026-12-21T10:30:00.000Z", run_id)
    approved = _approval("2026-12-21T08:00:00.000Z", run_id, status="approved")
    for a in (newest, oldest, approved, middle):
        fresh_store.put_approval(a)
    got = [a for a in fresh_store.list_pending() if a.run_id == run_id]
    assert [a.approval_id for a in got] == [
        oldest.approval_id,
        middle.approval_id,
        newest.approval_id,
    ]


def test_list_pending_paginates_and_stops_at_limit(
    fresh_store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = f"run#{_uid()}"
    for minute in range(5):
        fresh_store.put_approval(_approval(f"2026-12-21T07:0{minute}:00.000Z", run_id))
    monkeypatch.setattr(store_mod, "QUERY_PAGE_SIZE", 2)  # forces several pages
    everything = fresh_store.list_pending(limit=1000)
    three = fresh_store.list_pending(limit=3)
    assert three == everything[:3]
    created = [a.created_at for a in everything]
    assert created == sorted(created)
    assert len([a for a in everything if a.run_id == run_id]) == 5


def test_duplicate_event_key_raises_conflict(store: Store) -> None:
    event = _event(f"run#{_uid()}", "2026-12-21T10:00:00.000Z", None)
    store.append_event(event)
    with pytest.raises(ConflictError):
        store.append_event(event.model_copy(update={"actor": "intruder"}))
    assert store.events_for_run(event.run_id) == [event]


def test_events_for_run_in_sk_order_across_pages(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = f"run#{_uid()}"
    events = [_event(run_id, f"2026-12-21T10:00:0{i}.000Z", f"deal#{_uid()}") for i in (3, 0, 2, 1)]
    for e in events:
        store.append_event(e)
    monkeypatch.setattr(store_mod, "QUERY_PAGE_SIZE", 3)
    got = store.events_for_run(run_id)
    assert got == sorted(events, key=lambda e: e.sk)


def test_event_without_object_ref_stays_out_of_by_object(store: Store) -> None:
    run_id = f"run#{_uid()}"
    object_ref = f"deal#{_uid()}"
    with_ref = _event(run_id, "2026-12-21T10:00:01.000Z", object_ref)
    without_ref = _event(run_id, "2026-12-21T10:00:02.000Z", None)
    store.append_event(with_ref)
    store.append_event(without_ref)

    assert store.events_for_object(object_ref) == [with_ref]
    item = store._client.get_item(
        TableName=SETTINGS.audit_table,
        Key={"run_id": {"S": run_id}, "sk": {"S": without_ref.sk}},
    )["Item"]
    assert "object_ref" not in item  # absent, not NULL: keeps the GSI sparse
    assert store.events_for_run(run_id) == [with_ref, without_ref]


def test_events_for_object_spans_runs(store: Store) -> None:
    object_ref = f"deal#{_uid()}"
    a = _event(f"run#{_uid()}", "2026-12-21T10:00:01.000Z", object_ref)
    b = _event(f"run#{_uid()}", "2026-12-21T10:00:02.000Z", object_ref)
    store.append_event(b)
    store.append_event(a)
    assert store.events_for_object(object_ref) == [a, b]


# ------------------------------------------------------------ week 2 transitions
# Run on fresh_store: these tests exercise the real ConditionExpressions, which the
# unit tests' Stubber cannot evaluate.

T0 = "2026-12-21T12:00:00.000Z"


def _pending(fresh_store: Store, **over: Any) -> Approval:
    approval = _approval(T0, f"run#{_uid()}", **over)
    fresh_store.put_approval(approval)
    return approval


def test_full_note_lifecycle_bumps_version_each_step(fresh_store: Store) -> None:
    a = _pending(fresh_store)
    approved = fresh_store.decide(a.approval_id, "approved", "eric", 1)
    executing = fresh_store.mark_executing(a.approval_id, approved.version)
    done = fresh_store.mark_executed(a.approval_id, executing.version, {"note_id": "4001"})
    assert (approved.version, executing.version, done.version) == (2, 3, 4)
    assert done.status == "executed"
    assert done.decided_by == "eric"
    assert done.result == {"note_id": "4001"}
    assert fresh_store.get_approval(a.approval_id) == done


def test_second_decision_on_same_version_conflicts_and_keeps_first(fresh_store: Store) -> None:
    a = _pending(fresh_store)
    first = fresh_store.decide(a.approval_id, "rejected", "eric", 1, reason="no")
    with pytest.raises(ConflictError):
        fresh_store.decide(a.approval_id, "approved", "mallory", 1)
    assert fresh_store.get_approval(a.approval_id) == first


def test_decision_with_current_version_but_not_pending_conflicts(fresh_store: Store) -> None:
    a = _pending(fresh_store)
    approved = fresh_store.decide(a.approval_id, "approved", "eric", 1)
    with pytest.raises(ConflictError):
        fresh_store.decide(a.approval_id, "rejected", "eric", approved.version)


def test_decide_on_missing_item_conflicts_and_creates_nothing(fresh_store: Store) -> None:
    missing = f"it-missing-{_uid()}"
    with pytest.raises(ConflictError):
        fresh_store.decide(missing, "approved", "eric", 1)
    assert fresh_store.get_approval(missing) is None


def test_concurrent_approvals_exactly_one_wins(fresh_store: Store) -> None:
    a = _pending(fresh_store)
    approvers = [f"approver-{i}" for i in range(8)]

    def attempt(name: str) -> str:
        try:
            fresh_store.decide(a.approval_id, "approved", name, 1)
        except ConflictError:
            return "conflict"
        return name

    with ThreadPoolExecutor(max_workers=len(approvers)) as pool:
        outcomes = list(pool.map(attempt, approvers))
    winners = [o for o in outcomes if o != "conflict"]
    assert len(winners) == 1
    got = fresh_store.get_approval(a.approval_id)
    assert got is not None
    assert got.decided_by == winners[0]
    assert got.version == 2


def test_mark_executing_from_pending_conflicts(fresh_store: Store) -> None:
    a = _pending(fresh_store)
    with pytest.raises(ConflictError):
        fresh_store.mark_executing(a.approval_id, 1)


def test_mark_executing_twice_conflicts(fresh_store: Store) -> None:
    a = _pending(fresh_store)
    approved = fresh_store.decide(a.approval_id, "approved", "eric", 1)
    fresh_store.mark_executing(a.approval_id, approved.version)
    with pytest.raises(ConflictError):
        fresh_store.mark_executing(a.approval_id, approved.version)


def test_approved_non_draft_cannot_skip_executing(fresh_store: Store) -> None:
    a = _pending(fresh_store)
    approved = fresh_store.decide(a.approval_id, "approved", "eric", 1)
    with pytest.raises(ConflictError):
        fresh_store.mark_executed(a.approval_id, approved.version, {"x": 1})


def test_approved_draft_email_can_go_straight_to_executed(fresh_store: Store) -> None:
    a = _pending(
        fresh_store,
        tool="draft_email",
        payload={"contact_id": "2001", "subject": "Hi", "body": "Hello"},
        object_ref="contact#2001",
    )
    approved = fresh_store.decide(a.approval_id, "approved", "eric", 1)
    done = fresh_store.mark_executed(
        a.approval_id, approved.version, {"note": "draft stored for manual send"}
    )
    assert done.status == "executed"


def test_mark_failed_from_rejected_conflicts(fresh_store: Store) -> None:
    a = _pending(fresh_store)
    rejected = fresh_store.decide(a.approval_id, "rejected", "eric", 1)
    with pytest.raises(ConflictError):
        fresh_store.mark_failed(a.approval_id, rejected.version, "hubspot: NETWORK")


def test_mark_failed_from_executing_keeps_reason_and_result(fresh_store: Store) -> None:
    a = _pending(fresh_store)
    approved = fresh_store.decide(a.approval_id, "approved", "eric", 1)
    executing = fresh_store.mark_executing(a.approval_id, approved.version)
    failed = fresh_store.mark_failed(
        a.approval_id,
        executing.version,
        "stale: deal changed since proposal",
        {"current_now": {"amount": "9999"}},
    )
    assert failed.status == "failed"
    assert failed.result == {"current_now": {"amount": "9999"}}
    assert fresh_store.get_approval(a.approval_id) == failed


def test_decided_item_leaves_the_pending_queue(fresh_store: Store) -> None:
    a = _pending(fresh_store)
    fresh_store.decide(a.approval_id, "rejected", "eric", 1)
    assert a.approval_id not in {p.approval_id for p in fresh_store.list_pending(limit=100)}


# ------------------------------------------------------------ resent requests (F8)


class ResendingClient:
    """Sends every write twice and answers with the second reply, which is what DynamoDB
    sees when the first reply is lost and botocore resends the identical request."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    def update_item(self, **kw: Any) -> Any:
        self._client.update_item(**kw)
        return self._client.update_item(**kw)

    def put_item(self, **kw: Any) -> Any:
        self._client.put_item(**kw)
        return self._client.put_item(**kw)


@pytest.fixture
def resending(fresh_store: Store) -> Store:
    client: Any = ResendingClient(fresh_store._client)
    return Store(client, fresh_store._approvals, fresh_store._audit, fresh_store._spending)


def test_resent_transitions_succeed_and_bump_version_once_each(resending: Store) -> None:
    a = _pending(resending)
    approved = resending.decide(a.approval_id, "approved", "eric", 1)
    executing = resending.mark_executing(a.approval_id, approved.version)
    done = resending.mark_executed(a.approval_id, executing.version, {"note_id": "4001"})
    assert [(x.status, x.version) for x in (approved, executing, done)] == [
        ("approved", 2),
        ("executing", 3),
        ("executed", 4),
    ]
    assert resending.get_approval(a.approval_id) == done


def test_resent_mark_failed_succeeds(resending: Store) -> None:
    a = _pending(resending)
    approved = resending.decide(a.approval_id, "approved", "eric", 1)
    assert resending.mark_failed(a.approval_id, approved.version, "invalid payload").version == 3


def test_resent_event_is_stored_once(resending: Store) -> None:
    event = _event(f"run#{_uid()}", "2026-12-21T10:00:00.000Z", None)
    resending.append_event(event)
    assert resending.events_for_run(event.run_id) == [event]


def test_identical_simultaneous_decisions_have_one_winner(fresh_store: Store) -> None:
    a = _pending(fresh_store)
    now = datetime(2026, 12, 21, 16, tzinfo=UTC)

    def attempt(_: int) -> bool:
        try:
            fresh_store.decide(a.approval_id, "approved", "eric", 1, now=now)
        except ConflictError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(attempt, range(8))) == 1


def test_approve_over_http_with_every_write_resent_writes_once(resending: Store) -> None:
    calls: list[tuple[Any, ...]] = []
    executor = Executor(resending, FakeReader(calls, {}), FakeWriter(calls))
    a = _pending(resending, tool="propose_note", payload={"body": "hi", "deal_id": "1001"})
    api.app.dependency_overrides[api.get_store] = lambda: resending
    api.app.dependency_overrides[api.get_executor] = lambda: executor
    try:
        response = TestClient(api.app).post(
            f"/approvals/{a.approval_id}/approve",
            json={"expected_version": 1},
            headers={"X-Approver": "eric"},
        )
    finally:
        api.app.dependency_overrides.clear()
    assert response.status_code == 200
    assert response.json()["status"] == "executed"
    assert [c[1] for c in calls] == ["create_note"]
    events = [e.event_type for e in resending.events_for_run(a.run_id)]
    assert sorted(events) == ["approval_decided", "write_executed"]

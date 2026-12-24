"""Week 2 store transitions (decide, mark_*) against botocore Stubber.

Stubber checks the exact request we send; it cannot evaluate ConditionExpressions.
The conditions' real behavior is covered in tests/integration/test_store_dynamo.py.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import boto3
import pytest
from botocore.stub import Stubber

from agent.errors import ConflictError, StoreError
from agent.store import Store

APPROVALS = "approvals_t"
AUDIT = "audit_t"
AID = "01JFX3APPROVAL000000000000"
NOW = datetime(2026, 12, 21, 16, 0, 0, 250000, tzinfo=UTC)
NOW_ISO = "2026-12-21T16:00:00.250Z"
TOKEN = "01JTOKEN000000000000000000"
BASE_CONDITION = "attribute_exists(approval_id) AND #v = :ver AND "


@pytest.fixture
def client() -> Any:
    return boto3.client(
        "dynamodb",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )


@pytest.fixture
def stub(client: Any) -> Iterator[Stubber]:
    with Stubber(client) as s:
        yield s
        s.assert_no_pending_responses()


@pytest.fixture
def store(client: Any) -> Store:
    return Store(client, APPROVALS, AUDIT, "spending_t", new_token=lambda: TOKEN)


def _item(status: str, version: int, **extra: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "approval_id": {"S": AID},
        "status": {"S": status},
        "created_at": {"S": "2026-12-21T15:04:05.123Z"},
        "tool": {"S": "propose_note"},
        "payload": {"M": {"deal_id": {"S": "1001"}, "body": {"S": "hi"}}},
        "run_id": {"S": "run#01JFX2"},
        "requested_by": {"S": "agent"},
        "version": {"N": str(version)},
    }
    item.update(extra)
    return item


def _expect_update(
    stub: Stubber,
    *,
    sets: list[str],
    names: dict[str, str],
    values: dict[str, Any],
    condition: str,
    returned: dict[str, Any],
) -> None:
    """Every transition also stores its token and asks for the item on a failed condition."""
    stub.add_response(
        "update_item",
        {"Attributes": returned},
        {
            "TableName": APPROVALS,
            "Key": {"approval_id": {"S": AID}},
            "UpdateExpression": "SET " + ", ".join([*sets[:2], "#tok = :tok", *sets[2:]]),
            "ConditionExpression": BASE_CONDITION + condition,
            "ExpressionAttributeNames": {**names, "#tok": "transition_id"},
            "ExpressionAttributeValues": {**values, ":tok": {"S": TOKEN}},
            "ReturnValues": "ALL_NEW",
            "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
        },
    )


# ------------------------------------------------------------------ decide


def test_decide_approve_sends_guarded_update_and_returns_new_item(
    store: Store, stub: Stubber
) -> None:
    _expect_update(
        stub,
        sets=["#s = :to", "#v = #v + :one", "#f0 = :f0", "#f1 = :f1"],
        names={"#s": "status", "#v": "version", "#f0": "decided_by", "#f1": "decided_at"},
        values={
            ":to": {"S": "approved"},
            ":one": {"N": "1"},
            ":ver": {"N": "1"},
            ":from": {"S": "pending"},
            ":f0": {"S": "eric"},
            ":f1": {"S": NOW_ISO},
        },
        condition="(#s = :from)",
        returned=_item("approved", 2, decided_by={"S": "eric"}, decided_at={"S": NOW_ISO}),
    )
    got = store.decide(AID, "approved", "eric", 1, now=NOW)
    assert got.status == "approved"
    assert got.version == 2
    assert got.decided_by == "eric"
    assert got.decided_at == NOW_ISO


def test_decide_reject_writes_reason(store: Store, stub: Stubber) -> None:
    _expect_update(
        stub,
        sets=["#s = :to", "#v = #v + :one", "#f0 = :f0", "#f1 = :f1", "#f2 = :f2"],
        names={
            "#s": "status",
            "#v": "version",
            "#f0": "decided_by",
            "#f1": "decided_at",
            "#f2": "reason",
        },
        values={
            ":to": {"S": "rejected"},
            ":one": {"N": "1"},
            ":ver": {"N": "3"},
            ":from": {"S": "pending"},
            ":f0": {"S": "eric"},
            ":f1": {"S": NOW_ISO},
            ":f2": {"S": "duplicate note"},
        },
        condition="(#s = :from)",
        returned=_item("rejected", 4, reason={"S": "duplicate note"}),
    )
    got = store.decide(AID, "rejected", "eric", 3, reason="duplicate note", now=NOW)
    assert got.status == "rejected"
    assert got.reason == "duplicate note"


@pytest.mark.parametrize("status", ["pending", "executing", "executed", "failed", "bogus"])
def test_decide_refuses_non_decision_status_without_calling_dynamodb(
    store: Store, stub: Stubber, status: str
) -> None:
    with pytest.raises(ValueError):
        store.decide(AID, status, "eric", 1, now=NOW)  # type: ignore[arg-type]


@pytest.mark.parametrize("version", [0, -1, True, 1.0, "1"])
def test_transition_refuses_bad_expected_version_without_calling_dynamodb(
    store: Store, stub: Stubber, version: Any
) -> None:
    with pytest.raises(ValueError):
        store.decide(AID, "approved", "eric", version, now=NOW)


def test_decide_refuses_blank_approver(store: Store, stub: Stubber) -> None:
    with pytest.raises(ValueError):
        store.decide(AID, "approved", "  ", 1, now=NOW)


def test_decide_refuses_naive_datetime(store: Store, stub: Stubber) -> None:
    with pytest.raises(ValueError):
        store.decide(AID, "approved", "eric", 1, now=datetime(2026, 12, 21))


def test_condition_failure_is_conflict_with_update_message(store: Store, stub: Stubber) -> None:
    stub.add_client_error("update_item", service_error_code="ConditionalCheckFailedException")
    with pytest.raises(ConflictError) as info:
        store.decide(AID, "approved", "eric", 1, now=NOW)
    message = str(info.value)
    assert "decide" in message
    assert "already exists" not in message
    assert "status or version changed" in message


def test_other_update_error_is_store_error_not_conflict(store: Store, stub: Stubber) -> None:
    stub.add_client_error("update_item", service_error_code="ProvisionedThroughputExceeded")
    with pytest.raises(StoreError) as info:
        store.decide(AID, "approved", "eric", 1, now=NOW)
    assert not isinstance(info.value, ConflictError)


def test_update_returning_malformed_item_is_store_error(store: Store, stub: Stubber) -> None:
    stub.add_response("update_item", {"Attributes": {"approval_id": {"S": AID}}})
    with pytest.raises(StoreError):
        store.decide(AID, "approved", "eric", 1, now=NOW)


def test_update_returning_no_attributes_is_store_error(store: Store, stub: Stubber) -> None:
    stub.add_response("update_item", {})
    with pytest.raises(StoreError):
        store.decide(AID, "approved", "eric", 1, now=NOW)


# ------------------------------------------------------------------ mark_*


def test_mark_executing_requires_approved(store: Store, stub: Stubber) -> None:
    _expect_update(
        stub,
        sets=["#s = :to", "#v = #v + :one"],
        names={"#s": "status", "#v": "version"},
        values={
            ":to": {"S": "executing"},
            ":one": {"N": "1"},
            ":ver": {"N": "2"},
            ":from": {"S": "approved"},
        },
        condition="(#s = :from)",
        returned=_item("executing", 3),
    )
    got = store.mark_executing(AID, 2)
    assert got.status == "executing"
    assert got.version == 3


def test_mark_executed_from_executing_or_approved_draft_email_only(
    store: Store, stub: Stubber
) -> None:
    _expect_update(
        stub,
        sets=["#s = :to", "#v = #v + :one", "#f0 = :f0"],
        names={"#s": "status", "#v": "version", "#t": "tool", "#f0": "result"},
        values={
            ":to": {"S": "executed"},
            ":one": {"N": "1"},
            ":ver": {"N": "3"},
            ":executing": {"S": "executing"},
            ":approved": {"S": "approved"},
            ":draft": {"S": "draft_email"},
            ":f0": {"M": {"note_id": {"S": "4001"}, "count": {"N": "2"}}},
        },
        condition="(#s = :executing OR (#s = :approved AND #t = :draft))",
        returned=_item(
            "executed",
            4,
            result={"M": {"note_id": {"S": "4001"}, "count": {"N": "2"}}},
        ),
    )
    got = store.mark_executed(AID, 3, {"note_id": "4001", "count": 2})
    assert got.status == "executed"
    assert got.result == {"note_id": "4001", "count": 2}


def test_mark_failed_writes_reason_and_result(store: Store, stub: Stubber) -> None:
    _expect_update(
        stub,
        sets=["#s = :to", "#v = #v + :one", "#f0 = :f0", "#f1 = :f1"],
        names={"#s": "status", "#v": "version", "#f0": "reason", "#f1": "result"},
        values={
            ":to": {"S": "failed"},
            ":one": {"N": "1"},
            ":ver": {"N": "3"},
            ":executing": {"S": "executing"},
            ":approved": {"S": "approved"},
            ":f0": {"S": "stale: deal changed since proposal"},
            ":f1": {"M": {"current_now": {"M": {"amount": {"S": "9999"}}}}},
        },
        condition="(#s = :executing OR #s = :approved)",
        returned=_item("failed", 4, reason={"S": "stale: deal changed since proposal"}),
    )
    got = store.mark_failed(
        AID, 3, "stale: deal changed since proposal", {"current_now": {"amount": "9999"}}
    )
    assert got.status == "failed"
    assert got.reason == "stale: deal changed since proposal"


def test_mark_failed_without_result_omits_it(store: Store, stub: Stubber) -> None:
    _expect_update(
        stub,
        sets=["#s = :to", "#v = #v + :one", "#f0 = :f0"],
        names={"#s": "status", "#v": "version", "#f0": "reason"},
        values={
            ":to": {"S": "failed"},
            ":one": {"N": "1"},
            ":ver": {"N": "3"},
            ":executing": {"S": "executing"},
            ":approved": {"S": "approved"},
            ":f0": {"S": "hubspot: NOT_FOUND"},
        },
        condition="(#s = :executing OR #s = :approved)",
        returned=_item("failed", 4, reason={"S": "hubspot: NOT_FOUND"}),
    )
    assert store.mark_failed(AID, 3, "hubspot: NOT_FOUND").result is None


def test_mark_failed_refuses_blank_reason(store: Store, stub: Stubber) -> None:
    with pytest.raises(ValueError):
        store.mark_failed(AID, 3, " ")


def test_unencodable_result_is_store_error_without_calling_dynamodb(
    store: Store, stub: Stubber
) -> None:
    with pytest.raises(StoreError):
        store.mark_executed(AID, 3, {"bad": float("nan")})


# ------------------------------------------------------------------ resent requests (F8)
# botocore resends a request whose reply was lost; the resend then fails the condition
# because of our own first attempt. Only the token tells that apart from a real race.


def _condition_failed(stub: Stubber, op: str, item: dict[str, Any] | None) -> None:
    stub.add_client_error(
        op,
        service_error_code="ConditionalCheckFailedException",
        modeled_fields=None if item is None else {"Item": item},
    )


def test_failed_condition_with_own_token_is_success(store: Store, stub: Stubber) -> None:
    stored = _item("approved", 2, decided_by={"S": "eric"}, transition_id={"S": TOKEN})
    _condition_failed(stub, "update_item", stored)
    got = store.decide(AID, "approved", "eric", 1, now=NOW)
    assert (got.status, got.version, got.transition_id) == ("approved", 2, TOKEN)


@pytest.mark.parametrize(
    "token", [{}, {"transition_id": {"S": "01JOTHER"}}], ids=["no token", "other token"]
)
def test_identical_decision_without_own_token_is_conflict(
    store: Store, stub: Stubber, token: dict[str, Any]
) -> None:
    same = _item("approved", 2, decided_by={"S": "eric"}, decided_at={"S": NOW_ISO}, **token)
    _condition_failed(stub, "update_item", same)
    with pytest.raises(ConflictError):
        store.decide(AID, "approved", "eric", 1, now=NOW)


def test_failed_condition_on_missing_item_is_conflict(store: Store, stub: Stubber) -> None:
    _condition_failed(stub, "update_item", None)
    with pytest.raises(ConflictError):
        store.mark_executing(AID, 2)


def test_each_transition_uses_a_new_token() -> None:
    sent: list[str] = []

    class Recorder:
        def update_item(self, **kw: Any) -> dict[str, Any]:
            sent.append(kw["ExpressionAttributeValues"][":tok"]["S"])
            return {"Attributes": _item("executing", 3)}

    store = Store(Recorder(), APPROVALS, AUDIT, "spending_t")  # type: ignore[arg-type]
    store.mark_executing(AID, 2)
    store.mark_executing(AID, 2)
    assert len(set(sent)) == 2

"""agent/store.py against a real boto3 client with botocore Stubber (no network)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from botocore.exceptions import EndpointConnectionError
from botocore.stub import Stubber

from agent import store as store_mod
from agent.config import load_settings
from agent.errors import ConflictError, StoreError
from agent.models import Approval, AuditEvent
from agent.store import Store, client_config, local_credentials

APPROVALS = "approvals_t"
AUDIT = "audit_t"
SK1 = "2026-12-21T15:04:05.123Z#01JFX3AAAAAAAAAAAAAAAAAAAA"
SK2 = "2026-12-21T15:04:06.000Z#01JFX3BBBBBBBBBBBBBBBBBBBB"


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
    return Store(client, APPROVALS, AUDIT, "spending_t")


def _approval(**over: Any) -> Approval:
    data: dict[str, Any] = {
        "approval_id": "01JFX3APPROVAL000000000000",
        "status": "pending",
        "created_at": "2026-12-21T15:04:05.123Z",
        "tool": "propose_note",
        "payload": {"deal_id": "1001", "body": "hi", "amount": 2.5, "count": 3},
        "run_id": "run#01JFX2",
        "requested_by": "agent",
    }
    data.update(over)
    return Approval(**data)


def _approval_item(approval_id: str = "01JFX3APPROVAL000000000000") -> dict[str, Any]:
    return {
        "approval_id": {"S": approval_id},
        "status": {"S": "pending"},
        "created_at": {"S": "2026-12-21T15:04:05.123Z"},
        "tool": {"S": "propose_note"},
        "payload": {
            "M": {
                "deal_id": {"S": "1001"},
                "body": {"S": "hi"},
                "amount": {"N": "2.5"},
                "count": {"N": "3"},
            }
        },
        "run_id": {"S": "run#01JFX2"},
        "requested_by": {"S": "agent"},
        "version": {"N": "1"},
    }


def _event(sk: str = SK1, object_ref: str | None = "deal#1001") -> AuditEvent:
    return AuditEvent(
        run_id="run#01JFX2",
        sk=sk,
        event_type="tool_call",
        actor="agent",
        tool="get_deal",
        object_ref=object_ref,
        detail={"n": 7, "ratio": 0.5, "nested": {"ok": True, "none": None}},
    )


def _event_item(sk: str = SK1, object_ref: str | None = "deal#1001") -> dict[str, Any]:
    item: dict[str, Any] = {
        "run_id": {"S": "run#01JFX2"},
        "sk": {"S": sk},
        "event_type": {"S": "tool_call"},
        "actor": {"S": "agent"},
        "tool": {"S": "get_deal"},
        "detail": {
            "M": {
                "n": {"N": "7"},
                "ratio": {"N": "0.5"},
                "nested": {"M": {"ok": {"BOOL": True}, "none": {"NULL": True}}},
            }
        },
    }
    if object_ref is not None:
        item["object_ref"] = {"S": object_ref}
    return item


# put_approval / get_approval


def test_put_approval_sends_conditional_put_without_none_attributes(
    store: Store, stub: Stubber
) -> None:
    stub.add_response(
        "put_item",
        {},
        {
            "TableName": APPROVALS,
            "Item": _approval_item(),  # object_ref, decided_by, decided_at omitted
            "ConditionExpression": "attribute_not_exists(approval_id)",
            "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
        },
    )
    store.put_approval(_approval())


def test_put_approval_duplicate_raises_conflict(store: Store, stub: Stubber) -> None:
    stub.add_client_error("put_item", service_error_code="ConditionalCheckFailedException")
    with pytest.raises(ConflictError):
        store.put_approval(_approval())


def test_put_approval_other_client_error_is_store_error_not_conflict(
    store: Store, stub: Stubber
) -> None:
    stub.add_client_error("put_item", service_error_code="ProvisionedThroughputExceededException")
    with pytest.raises(StoreError) as info:
        store.put_approval(_approval())
    assert not isinstance(info.value, ConflictError)
    assert "ProvisionedThroughputExceededException" in str(info.value)


def test_get_approval_round_trips_numbers_as_int_and_float(store: Store, stub: Stubber) -> None:
    stub.add_response(
        "get_item",
        {"Item": _approval_item()},
        {
            "TableName": APPROVALS,
            "Key": {"approval_id": {"S": "01JFX3APPROVAL000000000000"}},
            "ConsistentRead": True,
        },
    )
    got = store.get_approval("01JFX3APPROVAL000000000000")
    assert got == _approval()
    assert got is not None
    assert type(got.version) is int
    assert type(got.payload["count"]) is int
    assert type(got.payload["amount"]) is float


def test_get_approval_missing_returns_none(store: Store, stub: Stubber) -> None:
    stub.add_response("get_item", {})
    assert store.get_approval("nope") is None


def test_get_approval_malformed_item_raises_store_error(store: Store, stub: Stubber) -> None:
    stub.add_response("get_item", {"Item": {"approval_id": {"S": "x"}, "status": {"S": "pending"}}})
    with pytest.raises(StoreError):
        store.get_approval("x")


# list_pending


def _pending_query(limit: int, start: dict[str, Any] | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {
        "TableName": APPROVALS,
        "IndexName": "by_status",
        "KeyConditionExpression": "#n = :v",
        "ExpressionAttributeNames": {"#n": "status"},
        "ExpressionAttributeValues": {":v": {"S": "pending"}},
        "ScanIndexForward": True,
        "Limit": limit,
    }
    if start is not None:
        params["ExclusiveStartKey"] = start
    return params


def test_list_pending_follows_last_evaluated_key(
    store: Store, stub: Stubber, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_mod, "QUERY_PAGE_SIZE", 2)
    lek = {
        "approval_id": {"S": "b"},
        "status": {"S": "pending"},
        "created_at": {"S": "2026-12-21T15:04:05.123Z"},
    }
    stub.add_response(
        "query",
        {"Items": [_approval_item("a"), _approval_item("b")], "LastEvaluatedKey": lek},
        _pending_query(2),
    )
    stub.add_response("query", {"Items": [_approval_item("c")]}, _pending_query(2, lek))
    got = store.list_pending()
    assert [a.approval_id for a in got] == ["a", "b", "c"]


def test_list_pending_stops_at_limit(
    store: Store, stub: Stubber, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_mod, "QUERY_PAGE_SIZE", 2)
    lek1 = {"approval_id": {"S": "b"}}
    lek2 = {"approval_id": {"S": "c"}}
    stub.add_response(
        "query",
        {"Items": [_approval_item("a"), _approval_item("b")], "LastEvaluatedKey": lek1},
        _pending_query(2),
    )
    # Only one more item is needed, so the second page asks for Limit=1.
    stub.add_response(
        "query",
        {"Items": [_approval_item("c")], "LastEvaluatedKey": lek2},
        _pending_query(1, lek1),
    )
    got = store.list_pending(limit=3)
    assert [a.approval_id for a in got] == ["a", "b", "c"]  # no third query


def test_list_pending_rejects_non_positive_limit(store: Store) -> None:
    with pytest.raises(ValueError):
        store.list_pending(limit=0)


# append_event / events


def test_append_event_conditional_put(store: Store, stub: Stubber) -> None:
    stub.add_response(
        "put_item",
        {},
        {
            "TableName": AUDIT,
            "Item": _event_item(),
            "ConditionExpression": "attribute_not_exists(run_id) AND attribute_not_exists(sk)",
            "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
        },
    )
    store.append_event(_event())


def test_append_event_without_object_ref_omits_attribute(store: Store, stub: Stubber) -> None:
    item = _event_item(object_ref=None)
    assert "object_ref" not in item
    stub.add_response(
        "put_item",
        {},
        {
            "TableName": AUDIT,
            "Item": item,
            "ConditionExpression": "attribute_not_exists(run_id) AND attribute_not_exists(sk)",
            "ReturnValuesOnConditionCheckFailure": "ALL_OLD",
        },
    )
    store.append_event(_event(object_ref=None))


def test_append_event_duplicate_raises_conflict(store: Store, stub: Stubber) -> None:
    stub.add_client_error("put_item", service_error_code="ConditionalCheckFailedException")
    with pytest.raises(ConflictError):
        store.append_event(_event())


def test_events_for_run_paginates_and_round_trips(
    store: Store, stub: Stubber, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_mod, "QUERY_PAGE_SIZE", 1)
    base = {
        "TableName": AUDIT,
        "KeyConditionExpression": "#n = :v",
        "ExpressionAttributeNames": {"#n": "run_id"},
        "ExpressionAttributeValues": {":v": {"S": "run#01JFX2"}},
        "ScanIndexForward": True,
        "Limit": 1,
    }
    lek = {"run_id": {"S": "run#01JFX2"}, "sk": {"S": SK1}}
    stub.add_response("query", {"Items": [_event_item(SK1)], "LastEvaluatedKey": lek}, base)
    stub.add_response(
        "query", {"Items": [_event_item(SK2, None)]}, {**base, "ExclusiveStartKey": lek}
    )
    got = store.events_for_run("run#01JFX2")
    assert got == [_event(SK1), _event(SK2, None)]
    assert type(got[0].detail["n"]) is int
    assert type(got[0].detail["ratio"]) is float
    assert got[0].detail["nested"] == {"ok": True, "none": None}


def test_events_for_object_queries_by_object_gsi(store: Store, stub: Stubber) -> None:
    stub.add_response(
        "query",
        {"Items": [_event_item(SK1), _event_item(SK2)]},
        {
            "TableName": AUDIT,
            "IndexName": "by_object",
            "KeyConditionExpression": "#n = :v",
            "ExpressionAttributeNames": {"#n": "object_ref"},
            "ExpressionAttributeValues": {":v": {"S": "deal#1001"}},
            "ScanIndexForward": True,
            "Limit": store_mod.QUERY_PAGE_SIZE,
        },
    )
    assert [e.sk for e in store.events_for_object("deal#1001")] == [SK1, SK2]


def test_query_client_error_is_store_error(store: Store, stub: Stubber) -> None:
    stub.add_client_error("query", service_error_code="ResourceNotFoundException")
    with pytest.raises(StoreError, match="ResourceNotFoundException"):
        store.events_for_run("run#x")


def test_botocore_error_is_store_error_without_endpoint_details() -> None:
    class Down:
        def query(self, **_: Any) -> Any:
            raise EndpointConnectionError(endpoint_url="http://secret-host:8000")

    s = Store(Down(), APPROVALS, AUDIT, "spending_t")  # type: ignore[arg-type]
    with pytest.raises(StoreError) as info:
        s.events_for_object("deal#1")
    assert str(info.value) == "DynamoDB events_for_object failed: EndpointConnectionError"


def test_unencodable_value_is_store_error(store: Store) -> None:
    with pytest.raises(StoreError):
        store.put_approval(_approval(payload={"bad": float("nan")}))


# from_settings / credentials


@pytest.mark.parametrize(
    "endpoint", ["http://localhost:8000", "http://127.0.0.1:8000", "http://dynamodb:8000"]
)
def test_local_endpoint_without_key_gets_dummy_credentials(endpoint: str) -> None:
    assert local_credentials(endpoint, env={}) == ("local", "local")


def test_local_endpoint_with_key_set_uses_default_chain() -> None:
    assert local_credentials("http://localhost:8000", env={"AWS_ACCESS_KEY_ID": "x"}) is None


def test_remote_endpoint_never_gets_dummy_credentials() -> None:
    assert local_credentials("https://dynamodb.us-east-1.amazonaws.com", env={}) is None


def test_from_settings_builds_client_for_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    s = load_settings(
        {
            "DYNAMODB_ENDPOINT": "http://localhost:8123",
            "AWS_REGION": "eu-west-1",
            "APPROVALS_TABLE": "a1",
            "AUDIT_TABLE": "b1",
            "SPENDING_TABLE": "c1",
        }
    )
    st = Store.from_settings(s)
    client = st._client
    assert client.meta.endpoint_url == "http://localhost:8123"
    assert client.meta.region_name == "eu-west-1"
    creds = client._request_signer._credentials  # type: ignore[attr-defined]
    assert creds.access_key == "local"
    assert (st._approvals, st._audit, st._spending) == ("a1", "b1", "c1")


def test_client_config_has_short_timeouts() -> None:
    cfg: Any = client_config()
    assert cfg.connect_timeout <= 5
    assert cfg.read_timeout <= 10

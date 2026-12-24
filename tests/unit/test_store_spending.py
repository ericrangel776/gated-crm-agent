"""Store's spending methods against botocore Stubber: lost replies, bad records, errors.

Stubber cannot evaluate conditions. tests/integration/test_spending_dynamo.py covers those.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import boto3
import pytest
from botocore.stub import Stubber

from agent.errors import StoreError
from agent.spending import DayStatus
from agent.store import Store, SwitchStatus

DAY = "2026-12-23"
RUN = "run#1"


@pytest.fixture
def client() -> Any:
    return boto3.client(
        "dynamodb", region_name="us-east-1", aws_access_key_id="t", aws_secret_access_key="t"
    )


@pytest.fixture
def stub(client: Any) -> Iterator[Stubber]:
    with Stubber(client) as s:
        yield s
        s.assert_no_pending_responses()


@pytest.fixture
def store(client: Any) -> Store:
    return Store(client, "a", "b", "spending_t")


def day_item(committed: int, **open_runs: int) -> dict[str, Any]:
    return {
        "pk": {"S": f"day#{DAY}"},
        "committed": {"N": str(committed)},
        "open": {"M": {k.replace("_", "#"): {"N": str(v)} for k, v in open_runs.items()}},
    }


def condition_failed(stub: Stubber, item: Any) -> None:
    stub.add_client_error(
        "update_item",
        "ConditionalCheckFailedException",
        modeled_fields={} if item is None else {"Item": item},
    )


def test_reserve_that_fits_is_granted(store: Store, stub: Stubber) -> None:
    stub.add_response("put_item", {})
    stub.add_response("update_item", {"Attributes": day_item(500, run_1=500)})
    assert store.reserve(DAY, RUN, 500, 3000) is True


def test_reserve_that_does_not_fit_is_refused(store: Store, stub: Stubber) -> None:
    stub.add_client_error("put_item", "ConditionalCheckFailedException")  # the day exists
    condition_failed(stub, day_item(2600, run_2=500))
    assert store.reserve(DAY, RUN, 500, 3000) is False


def test_resent_reserve_that_already_succeeded_is_granted(store: Store, stub: Stubber) -> None:
    stub.add_client_error("put_item", "ConditionalCheckFailedException")  # the day exists
    condition_failed(stub, day_item(3000, run_1=500))
    assert store.reserve(DAY, RUN, 500, 3000) is True


def test_resent_settle_that_already_succeeded_is_done(store: Store, stub: Stubber) -> None:
    condition_failed(stub, day_item(20))
    store.settle(DAY, RUN, 500, 20)


def test_settle_without_any_record_of_the_day_is_an_error(store: Store, stub: Stubber) -> None:
    condition_failed(stub, None)
    with pytest.raises(StoreError):
        store.settle(DAY, RUN, 500, 20)


def test_unknown_day_has_nothing_committed(store: Store, stub: Stubber) -> None:
    stub.add_response("get_item", {})
    assert store.day_status(DAY) == DayStatus(DAY, 0, {})


def test_day_status_reads_consistently(store: Store, stub: Stubber) -> None:
    stub.add_response(
        "get_item",
        {"Item": day_item(700, run_1=500)},
        {"TableName": "spending_t", "Key": {"pk": {"S": f"day#{DAY}"}}, "ConsistentRead": True},
    )
    assert store.day_status(DAY) == DayStatus(DAY, 700, {"run#1": 500})


DAMAGED = {
    "committed is missing": {"open": {"M": {"run#9": {"N": "500"}}}},
    "committed is negative": {"committed": {"N": "-9"}, "open": {"M": {}}},
    "committed is a fraction": {"committed": {"N": "1.5"}, "open": {"M": {}}},
    "open is missing": {"committed": {"N": "5"}},
    "open holds text": {"committed": {"N": "5"}, "open": {"M": {"run#9": {"S": "x"}}}},
}


@pytest.mark.parametrize("name", DAMAGED)
@pytest.mark.parametrize("accepted", [True, False], ids=["accepted", "refused"])
def test_no_run_starts_on_a_damaged_day(
    store: Store, stub: Stubber, name: str, accepted: bool
) -> None:
    stub.add_client_error("put_item", "ConditionalCheckFailedException")
    if accepted:
        stub.add_response("update_item", {"Attributes": DAMAGED[name]})
    else:
        condition_failed(stub, DAMAGED[name])
    with pytest.raises(StoreError, match="damaged"):
        store.reserve(DAY, RUN, 500, 3000)


def test_damaged_day_is_an_error(store: Store, stub: Stubber) -> None:
    stub.add_response("get_item", {"Item": {"pk": {"S": f"day#{DAY}"}, "committed": {"S": "x"}}})
    with pytest.raises(StoreError, match="damaged"):
        store.day_status(DAY)


def test_missing_switch_record_is_off(store: Store, stub: Stubber) -> None:
    stub.add_response(
        "get_item",
        {},
        {"TableName": "spending_t", "Key": {"pk": {"S": "switch"}}, "ConsistentRead": True},
    )
    assert store.switch_status() == SwitchStatus(enabled=False, changed_at=None)


@pytest.mark.parametrize(
    ("stored", "enabled"),
    [({"BOOL": True}, True), ({"BOOL": False}, False), ({"S": "true"}, False), ({"N": "1"}, False)],
)
def test_only_a_stored_true_is_on(store: Store, stub: Stubber, stored: Any, enabled: bool) -> None:
    item = {"pk": {"S": "switch"}, "enabled": stored, "changed_at": {"S": "t"}}
    stub.add_response("get_item", {"Item": item})
    assert store.spending_enabled() is enabled


def test_set_switch_stores_the_state_and_the_time(store: Store, stub: Stubber) -> None:
    stub.add_response(
        "put_item",
        {},
        {
            "TableName": "spending_t",
            "Item": {
                "pk": {"S": "switch"},
                "enabled": {"BOOL": False},
                "changed_at": {"S": "2026-12-23T12:00:00.000Z"},
            },
        },
    )
    store.set_switch(False, datetime(2026, 12, 23, 12, tzinfo=UTC))


@pytest.mark.parametrize("operation", ["spending_enabled", "reserve", "settle", "set_switch"])
def test_missing_table_is_a_store_error(store: Store, stub: Stubber, operation: str) -> None:
    calls: dict[str, tuple[str, Any]] = {
        "spending_enabled": ("get_item", store.spending_enabled),
        "reserve": ("put_item", lambda: store.reserve(DAY, RUN, 1, 2)),
        "settle": ("update_item", lambda: store.settle(DAY, RUN, 1, 0)),
        "set_switch": ("put_item", lambda: store.set_switch(True, datetime.now(UTC))),
    }
    api_call, run = calls[operation]
    stub.add_client_error(api_call, "ResourceNotFoundException")
    with pytest.raises(StoreError, match="ResourceNotFoundException"):
        run()

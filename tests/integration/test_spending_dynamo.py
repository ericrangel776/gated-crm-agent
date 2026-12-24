"""Reservations and the switch against DynamoDB Local, on a table of their own.

Needs: docker compose up -d --build --wait && uv run python scripts/seed.py
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from agent.config import load_settings
from agent.errors import StoreError
from agent.spending import DayStatus
from agent.store import Store, SwitchStatus
from scripts.seed import ensure_switch, spending_table_spec
from tests.integration.test_store_dynamo import ResendingClient

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def store() -> Iterator[Store]:
    settings = replace(load_settings(), spending_table=f"spending-it-{uuid4().hex[:12]}")
    s = Store.from_settings(settings)
    client: Any = s._client
    try:
        client.create_table(**spending_table_spec(settings.spending_table))
    except Exception as exc:
        pytest.fail(f"DynamoDB not ready: is docker compose up? ({type(exc).__name__})")
    client.get_waiter("table_exists").wait(TableName=settings.spending_table)
    try:
        yield s
    finally:
        client.delete_table(TableName=settings.spending_table)


@pytest.fixture
def day() -> str:
    return f"test-{uuid4().hex}"  # one item per test


@pytest.fixture
def resending(store: Store) -> Store:
    client: Any = ResendingClient(store._client)
    return Store(client, "unused", "unused", store._spending)


def test_twenty_reservations_at_once_with_room_for_six_let_six_through(
    store: Store, day: str
) -> None:
    def attempt(i: int) -> bool:
        return store.reserve(day, f"run#{i}", 500_000, 3_000_000)

    with ThreadPoolExecutor(max_workers=20) as pool:
        granted = list(pool.map(attempt, range(20)))
    assert sum(granted) == 6
    status = store.day_status(day)
    assert status.committed_micro == 3_000_000
    assert status.open_runs == {f"run#{i}": 500_000 for i, ok in enumerate(granted) if ok}


def test_resent_reserve_is_granted_and_counted_once(resending: Store, day: str) -> None:
    assert resending.reserve(day, "run#1", 500, 500) is True
    assert resending.day_status(day) == DayStatus(day, 500, {"run#1": 500})


def test_repeated_settle_gives_money_back_once(resending: Store, day: str) -> None:
    resending.reserve(day, "run#1", 500, 3000)
    resending.reserve(day, "run#2", 500, 3000)
    resending.settle(day, "run#1", 500, 20)
    resending.settle(day, "run#1", 500, 20)
    assert resending.day_status(day) == DayStatus(day, 520, {"run#2": 500})


def test_cost_above_the_reservation_is_charged_in_full(store: Store, day: str) -> None:
    store.reserve(day, "run#1", 500, 3000)
    store.settle(day, "run#1", 500, 620)
    assert store.day_status(day) == DayStatus(day, 620, {})


def test_settled_money_can_be_reserved_again(store: Store, day: str) -> None:
    assert store.reserve(day, "run#1", 500, 500)
    assert not store.reserve(day, "run#2", 500, 500)
    store.settle(day, "run#1", 500, 0)
    assert store.reserve(day, "run#2", 500, 500)


def test_seed_creates_the_switch_on_but_never_turns_it_back_on(store: Store) -> None:
    client: Any = store._client
    assert store.switch_status() == SwitchStatus(enabled=False, changed_at=None)
    assert ensure_switch(client, store._spending) == "created"
    assert store.spending_enabled()
    store.set_switch(False, datetime(2026, 12, 23, tzinfo=UTC))
    assert ensure_switch(client, store._spending) == "exists"
    assert store.switch_status() == SwitchStatus(False, "2026-12-23T00:00:00.000Z")


@pytest.mark.parametrize(
    "damaged",
    [
        {"open": {"M": {"run#9": {"N": "3000"}}}},  # `committed` lost: must not count as 0
        {"committed": {"N": "-9000"}, "open": {"M": {}}},
        {"committed": {"N": "1.5"}, "open": {"M": {}}},
        {"committed": {"N": "5"}},
        {"committed": {"N": "5"}, "open": {"M": {"run#9": {"S": "x"}}}},
    ],
)
def test_no_run_starts_on_a_damaged_day(store: Store, day: str, damaged: dict[str, Any]) -> None:
    item = {"pk": {"S": f"day#{day}"}, **damaged}
    store._client.put_item(TableName=store._spending, Item=item)
    with pytest.raises(StoreError):
        store.reserve(day, "run#1", 500, 3000)

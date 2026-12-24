"""The stack keeps its tables in a volume, so these tests remove the approvals they leave pending.

`GET /approvals` shows at most the 100 oldest: leftovers of earlier runs would push new ones off
the list.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from agent.config import load_settings
from agent.store import Store

# Who these tests propose as. The real callers are agent:cli, agent:redteam and agent:demo.
TEST_ACTORS = frozenset({"agent", "agent:integration", "integration-agent", "integration-test"})


def _pending_ids(client: Any, table: str) -> set[str]:
    pages = client.get_paginator("query").paginate(
        TableName=table,
        IndexName="by_status",
        KeyConditionExpression="#s = :pending",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":pending": {"S": "pending"}},
    )
    return {
        item["approval_id"]["S"]
        for page in pages
        for item in page["Items"]
        if item["requested_by"]["S"] in TEST_ACTORS
    }


@pytest.fixture(scope="session", autouse=True)
def remove_own_pending_approvals() -> Iterator[None]:
    settings = load_settings()
    client: Any = Store.from_settings(settings)._client
    table = settings.approvals_table
    try:
        before = _pending_ids(client, table)
    except Exception as exc:
        pytest.fail(f"DynamoDB not ready: docker compose up, then seed ({type(exc).__name__})")
    yield
    for approval_id in _pending_ids(client, table) - before:
        client.delete_item(TableName=table, Key={"approval_id": {"S": approval_id}})

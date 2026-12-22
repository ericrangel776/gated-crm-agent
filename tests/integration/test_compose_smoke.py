"""Smoke test against the running compose stack.

Needs: docker compose up -d --build --wait && uv run python scripts/seed.py
"""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import boto3
import httpx
import pytest

from scripts.seed import client_kwargs, load_config

pytestmark = pytest.mark.integration

AGENT_URL = "http://localhost:8080"
CFG = load_config()
AUTH = {"Authorization": "Bearer smoke-test"}


@pytest.fixture(scope="module")
def dynamo() -> Any:
    client = boto3.client("dynamodb", **client_kwargs(CFG))  # type: ignore[call-overload]
    try:
        client.list_tables()
    except Exception as exc:
        pytest.fail(
            f"DynamoDB not reachable at {CFG.dynamodb_endpoint}: is docker compose up? ({exc})"
        )
    return client


def _get(url: str, **kwargs: Any) -> httpx.Response:
    try:
        return httpx.get(url, timeout=5, **kwargs)
    except httpx.ConnectError as exc:
        pytest.fail(f"{url} not reachable: is docker compose up? ({exc})")


def test_agent_health_is_ok() -> None:
    response = _get(f"{AGENT_URL}/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_mock_hubspot_requires_bearer_token() -> None:
    response = _get(f"{CFG.mock_hubspot_url}/crm/v3/objects/deals")
    assert response.status_code == 401


def test_mock_hubspot_search_returns_closed_won_deals() -> None:
    _get(f"{CFG.mock_hubspot_url}/health")
    body = {
        "filterGroups": [
            {"filters": [{"propertyName": "dealstage", "operator": "EQ", "value": "closedwon"}]}
        ]
    }
    response = httpx.post(
        f"{CFG.mock_hubspot_url}/crm/v3/objects/deals/search", json=body, headers=AUTH, timeout=5
    )
    assert response.status_code == 200
    data = response.json()
    assert data["total"] > 0
    assert all(r["properties"]["dealstage"] == "closedwon" for r in data["results"])


def test_approvals_table_has_expected_keys(dynamo: Any) -> None:
    table = dynamo.describe_table(TableName=CFG.approvals_table)["Table"]
    assert table["KeySchema"] == [{"AttributeName": "approval_id", "KeyType": "HASH"}]
    gsis = {g["IndexName"]: g["KeySchema"] for g in table["GlobalSecondaryIndexes"]}
    assert gsis == {
        "by_status": [
            {"AttributeName": "status", "KeyType": "HASH"},
            {"AttributeName": "created_at", "KeyType": "RANGE"},
        ]
    }


def test_audit_table_has_expected_keys(dynamo: Any) -> None:
    table = dynamo.describe_table(TableName=CFG.audit_table)["Table"]
    assert table["KeySchema"] == [
        {"AttributeName": "run_id", "KeyType": "HASH"},
        {"AttributeName": "sk", "KeyType": "RANGE"},
    ]
    gsis = {g["IndexName"]: g["KeySchema"] for g in table["GlobalSecondaryIndexes"]}
    assert gsis == {
        "by_object": [
            {"AttributeName": "object_ref", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ]
    }


def test_pending_approval_is_found_through_by_status(dynamo: Any) -> None:
    approval_id = f"smoke-{uuid4()}"
    created_at = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    dynamo.put_item(
        TableName=CFG.approvals_table,
        Item={
            "approval_id": {"S": approval_id},
            "status": {"S": "pending"},
            "created_at": {"S": created_at},
            "tool": {"S": "propose_note"},
            # A complete Approval item: a partial one would break Store.list_pending.
            "payload": {"M": {"deal_id": {"S": "1001"}, "body": {"S": "smoke"}}},
            "object_ref": {"S": "deal#1001"},
            "run_id": {"S": f"run#{approval_id}"},
            "requested_by": {"S": "smoke-test"},
            "version": {"N": "1"},
        },
    )
    try:
        result = dynamo.query(
            TableName=CFG.approvals_table,
            IndexName="by_status",
            KeyConditionExpression="#s = :pending",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":pending": {"S": "pending"}},
        )
        ids = [item["approval_id"]["S"] for item in result["Items"]]
        assert approval_id in ids
    finally:
        # Test data only (DynamoDB Local), so it doesn't pile up in the shared pending queue.
        dynamo.delete_item(TableName=CFG.approvals_table, Key={"approval_id": {"S": approval_id}})

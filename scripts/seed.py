"""Create the DynamoDB tables and reset the mock HubSpot store.

Run from the repo root: `uv run python -m scripts.seed`. Idempotent: existing tables
are left as-is, and so is the spending switch: a new one is on, an existing one never changes.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol
from urllib.parse import urlparse

import boto3
import httpx
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.type_defs import CreateTableInputTypeDef
    from mypy_boto3_dynamodb.waiter import TableExistsWaiter

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "dynamodb"})
WAIT_ATTEMPTS = 30
WAIT_INTERVAL_S = 1.0
WAIT_DEADLINE_S = 30.0
MOCK_RESET_TIMEOUT_S = 10.0


class DynamoClient(Protocol):
    """The slice of the boto3 DynamoDB client this script uses (lets tests pass a fake)."""

    def list_tables(self) -> Mapping[str, Any]: ...

    def create_table(self, **kwargs: Any) -> Any: ...

    def put_item(self, **kwargs: Any) -> Any: ...

    def get_waiter(self, waiter_name: Literal["table_exists"]) -> TableExistsWaiter: ...


@dataclass(frozen=True)
class Config:
    dynamodb_endpoint: str
    region: str
    approvals_table: str
    audit_table: str
    spending_table: str
    mock_hubspot_url: str


def load_config(env: Mapping[str, str] | None = None) -> Config:
    e = os.environ if env is None else env
    return Config(
        dynamodb_endpoint=e.get("DYNAMODB_ENDPOINT", "http://localhost:8000"),
        region=e.get("AWS_REGION", "us-east-1"),
        approvals_table=e.get("APPROVALS_TABLE", "approvals"),
        audit_table=e.get("AUDIT_TABLE", "audit_log"),
        spending_table=e.get("SPENDING_TABLE", "spending"),
        mock_hubspot_url=e.get("MOCK_HUBSPOT_URL", "http://localhost:8081"),
    )


def approvals_table_spec(name: str) -> CreateTableInputTypeDef:
    """approvals: PK approval_id; GSI by_status (status, created_at) for the pending queue."""
    return {
        "TableName": name,
        "BillingMode": "PAY_PER_REQUEST",
        "AttributeDefinitions": [
            {"AttributeName": "approval_id", "AttributeType": "S"},
            {"AttributeName": "status", "AttributeType": "S"},
            {"AttributeName": "created_at", "AttributeType": "S"},
        ],
        "KeySchema": [{"AttributeName": "approval_id", "KeyType": "HASH"}],
        "GlobalSecondaryIndexes": [
            {
                "IndexName": "by_status",
                "KeySchema": [
                    {"AttributeName": "status", "KeyType": "HASH"},
                    {"AttributeName": "created_at", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    }


def audit_table_spec(name: str) -> CreateTableInputTypeDef:
    """audit_log: PK run_id, SK `<ts>#<event_id>`; sparse GSI by_object (object_ref, sk)."""
    return {
        "TableName": name,
        "BillingMode": "PAY_PER_REQUEST",
        "AttributeDefinitions": [
            {"AttributeName": "run_id", "AttributeType": "S"},
            {"AttributeName": "sk", "AttributeType": "S"},
            {"AttributeName": "object_ref", "AttributeType": "S"},
        ],
        "KeySchema": [
            {"AttributeName": "run_id", "KeyType": "HASH"},
            {"AttributeName": "sk", "KeyType": "RANGE"},
        ],
        "GlobalSecondaryIndexes": [
            {
                "IndexName": "by_object",
                "KeySchema": [
                    {"AttributeName": "object_ref", "KeyType": "HASH"},
                    {"AttributeName": "sk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    }


def spending_table_spec(name: str) -> CreateTableInputTypeDef:
    """spending: PK pk, "switch" or "day#<UTC date>". No index."""
    return {
        "TableName": name,
        "BillingMode": "PAY_PER_REQUEST",
        "AttributeDefinitions": [{"AttributeName": "pk", "AttributeType": "S"}],
        "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}],
    }


def ensure_switch(client: DynamoClient, table: str) -> str:
    """Create the spending switch as on if it is missing. Returns 'created' or 'exists'."""
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    try:
        client.put_item(
            TableName=table,
            Item={
                "pk": {"S": "switch"},
                "enabled": {"BOOL": True},
                "changed_at": {"S": now},
            },
            ConditionExpression="attribute_not_exists(pk)",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
        return "exists"
    return "created"


def client_kwargs(cfg: Config, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """boto3.client kwargs. Dummy credentials only for a local endpoint with none set."""
    e = os.environ if env is None else env
    kwargs = {"endpoint_url": cfg.dynamodb_endpoint, "region_name": cfg.region}
    host = urlparse(cfg.dynamodb_endpoint).hostname
    if host in LOCAL_HOSTS and "AWS_ACCESS_KEY_ID" not in e:
        # DynamoDB Local ignores credentials, but botocore refuses to sign without some.
        kwargs["aws_access_key_id"] = "local"
        kwargs["aws_secret_access_key"] = "local"
    return kwargs


def client_config() -> BotoConfig:
    """One quick try per call, so wait_for_dynamo's own loop controls the total wait."""
    return BotoConfig(
        connect_timeout=1, read_timeout=5, retries={"max_attempts": 1, "mode": "standard"}
    )


def wait_for_dynamo(
    client: DynamoClient,
    attempts: int = WAIT_ATTEMPTS,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    deadline_s: float = WAIT_DEADLINE_S,
) -> bool:
    """Call list_tables until it answers; False after `attempts` failures or `deadline_s`."""
    start = monotonic()
    for i in range(attempts):
        try:
            client.list_tables()
            return True
        except (BotoCoreError, ClientError):
            if i == attempts - 1 or monotonic() - start >= deadline_s:
                return False
            sleep(WAIT_INTERVAL_S)
    return False


def ensure_table(client: DynamoClient, spec: CreateTableInputTypeDef) -> str:
    """Create the table if missing and wait for ACTIVE. Returns 'created' or 'exists'."""
    name = spec["TableName"]
    existing = set(client.list_tables().get("TableNames", []))
    if name in existing:
        print(f"table {name}: already exists, left as-is")
        status = "exists"
    else:
        client.create_table(**spec)
        status = "created"
    client.get_waiter("table_exists").wait(
        TableName=name, WaiterConfig={"Delay": 1, "MaxAttempts": WAIT_ATTEMPTS}
    )
    return status


def reset_mock(base_url: str) -> Any:
    resp = httpx.post(f"{base_url.rstrip('/')}/_mock/reset", timeout=MOCK_RESET_TIMEOUT_S)
    resp.raise_for_status()
    return resp.json()


def main(sleep: Callable[[float], None] = time.sleep) -> int:
    cfg = load_config()
    client: DynamoClient = boto3.client(  # type: ignore[call-overload]
        "dynamodb", config=client_config(), **client_kwargs(cfg)
    )

    if not wait_for_dynamo(client, sleep=sleep):
        print(f"DynamoDB not reachable at {cfg.dynamodb_endpoint}: is docker compose up?")
        return 1

    for spec in (
        approvals_table_spec(cfg.approvals_table),
        audit_table_spec(cfg.audit_table),
        spending_table_spec(cfg.spending_table),
    ):
        status = ensure_table(client, spec)
        print(f"table {spec['TableName']}: {status}, ACTIVE")
    if ensure_switch(client, cfg.spending_table) == "created":
        print("spending switch: created, on")
    else:
        print("spending switch: already exists, left as-is")

    try:
        counts = reset_mock(cfg.mock_hubspot_url)
    except httpx.HTTPError as exc:
        print(f"mock HubSpot reset failed at {cfg.mock_hubspot_url}: {exc}")
        return 1
    print(f"mock HubSpot reset: {counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

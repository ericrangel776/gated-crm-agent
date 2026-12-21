"""DynamoDB access for the approvals and audit_log tables.

approvals: PK approval_id; GSI by_status (status, created_at) for the pending queue.
audit_log: PK run_id, SK "<ts>#<event_id>"; sparse GSI by_object (object_ref, sk).
See docs/specs/week0-scaffold.md for the full key design.

Encoding rules:
- Top-level attributes whose value is None are omitted, never written as NULL, so an
  event with no object_ref stays out of the by_object GSI (a sparse index).
- Python floats are written as DynamoDB numbers via Decimal(str(value)).
- Numbers read back become `int` when integral and `float` otherwise, at any depth
  (so `version` is an int, and a payload value written as 2.0 comes back as 2).
- Nested None values (inside payload/detail) are kept as NULL and come back as None.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError

from agent.config import Settings
from agent.errors import ConflictError, StoreError
from agent.models import Approval, AuditEvent

if TYPE_CHECKING:
    from mypy_boto3_dynamodb import DynamoDBClient
    from mypy_boto3_dynamodb.type_defs import QueryInputTypeDef

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "dynamodb"})
BY_STATUS_INDEX = "by_status"
BY_OBJECT_INDEX = "by_object"
# Limit sent on every Query page. Tests lower it to force pagination.
QUERY_PAGE_SIZE = 100

_serializer = TypeSerializer()
_deserializer = TypeDeserializer()


def local_credentials(
    endpoint: str, env: Mapping[str, str] | None = None
) -> tuple[str, str] | None:
    """("local", "local") for a local endpoint when no key is set; else None (boto3 chain).

    Same rule as scripts/seed.py client_kwargs. DynamoDB Local ignores credentials,
    but botocore refuses to sign without some.
    """
    e = os.environ if env is None else env
    if urlparse(endpoint).hostname in LOCAL_HOSTS and "AWS_ACCESS_KEY_ID" not in e:
        return ("local", "local")
    return None


def client_config() -> BotoConfig:
    """Short timeouts so a down DynamoDB fails fast instead of hanging a request."""
    return BotoConfig(
        connect_timeout=2, read_timeout=5, retries={"max_attempts": 2, "mode": "standard"}
    )


def _to_dynamo(value: Any) -> Any:
    """Floats -> Decimal (TypeSerializer rejects float), recursively."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _to_dynamo(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_to_dynamo(v) for v in value]
    return value


def _from_dynamo(value: Any) -> Any:
    """Decimal -> int if integral else float, recursively."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _from_dynamo(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_from_dynamo(v) for v in value]
    if isinstance(value, set):
        return {_from_dynamo(v) for v in value}
    return value


def _serialize(data: Mapping[str, Any]) -> dict[str, Any]:
    try:
        return {k: _serializer.serialize(_to_dynamo(v)) for k, v in data.items() if v is not None}
    except (TypeError, ArithmeticError) as exc:
        raise StoreError(f"cannot encode item for DynamoDB: {type(exc).__name__}") from exc


def _deserialize(item: Mapping[str, Any]) -> dict[str, Any]:
    return {k: _from_dynamo(_deserializer.deserialize(v)) for k, v in item.items()}


def _store_error(op: str, exc: Exception) -> StoreError:
    """Map a botocore error to StoreError. Only the error code/class goes in the message."""
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "Unknown")
        if code == "ConditionalCheckFailedException":
            return ConflictError(f"DynamoDB {op}: item already exists")
        return StoreError(f"DynamoDB {op} failed: {code}")
    return StoreError(f"DynamoDB {op} failed: {type(exc).__name__}")


class Store:
    """Approval queue and audit log on DynamoDB (low-level client)."""

    def __init__(self, client: DynamoDBClient, approvals_table: str, audit_table: str) -> None:
        self._client = client
        self._approvals = approvals_table
        self._audit = audit_table

    @classmethod
    def from_settings(cls, s: Settings) -> Store:
        key_id, secret = local_credentials(s.dynamodb_endpoint) or (None, None)
        client = boto3.client(
            "dynamodb",
            endpoint_url=s.dynamodb_endpoint,
            region_name=s.region,
            config=client_config(),
            aws_access_key_id=key_id,
            aws_secret_access_key=secret,
        )
        return cls(client, s.approvals_table, s.audit_table)

    # approvals

    def put_approval(self, approval: Approval) -> None:
        """Write a new approval. ConflictError if approval_id already exists."""
        item = _serialize(approval.model_dump())
        try:
            self._client.put_item(
                TableName=self._approvals,
                Item=item,
                ConditionExpression="attribute_not_exists(approval_id)",
            )
        except (ClientError, BotoCoreError) as exc:
            raise _store_error("put_approval", exc) from exc

    def get_approval(self, approval_id: str) -> Approval | None:
        try:
            resp = self._client.get_item(
                TableName=self._approvals,
                Key={"approval_id": {"S": approval_id}},
                ConsistentRead=True,
            )
        except (ClientError, BotoCoreError) as exc:
            raise _store_error("get_approval", exc) from exc
        item = resp.get("Item")
        return None if item is None else self._approval(item)

    def list_pending(self, limit: int = 50) -> list[Approval]:
        """Pending approvals, oldest created_at first, at most `limit`."""
        if limit < 1:
            raise ValueError("limit must be >= 1")
        out: list[Approval] = []
        params: QueryInputTypeDef = {
            "TableName": self._approvals,
            "IndexName": BY_STATUS_INDEX,
            "KeyConditionExpression": "#n = :v",
            "ExpressionAttributeNames": {"#n": "status"},
            "ExpressionAttributeValues": {":v": {"S": "pending"}},
            "ScanIndexForward": True,
        }
        for item in self._query("list_pending", params, limit):
            out.append(self._approval(item))
        return out

    # audit log

    def append_event(self, event: AuditEvent) -> None:
        """Append one event. ConflictError if (run_id, sk) already exists."""
        item = _serialize(event.model_dump())
        try:
            self._client.put_item(
                TableName=self._audit,
                Item=item,
                ConditionExpression="attribute_not_exists(run_id) AND attribute_not_exists(sk)",
            )
        except (ClientError, BotoCoreError) as exc:
            raise _store_error("append_event", exc) from exc

    def events_for_run(self, run_id: str) -> list[AuditEvent]:
        """All events of one run, sk ascending."""
        params: QueryInputTypeDef = {
            "TableName": self._audit,
            "KeyConditionExpression": "#n = :v",
            "ExpressionAttributeNames": {"#n": "run_id"},
            "ExpressionAttributeValues": {":v": {"S": run_id}},
            "ScanIndexForward": True,
        }
        return [self._event(i) for i in self._query("events_for_run", params, None)]

    def events_for_object(self, object_ref: str) -> list[AuditEvent]:
        """All events touching one CRM object across runs (by_object GSI), sk ascending."""
        params: QueryInputTypeDef = {
            "TableName": self._audit,
            "IndexName": BY_OBJECT_INDEX,
            "KeyConditionExpression": "#n = :v",
            "ExpressionAttributeNames": {"#n": "object_ref"},
            "ExpressionAttributeValues": {":v": {"S": object_ref}},
            "ScanIndexForward": True,
        }
        return [self._event(i) for i in self._query("events_for_object", params, None)]

    # helpers

    def _query(
        self, op: str, params: QueryInputTypeDef, limit: int | None
    ) -> list[Mapping[str, Any]]:
        """Run a Query, following LastEvaluatedKey; stop once `limit` items are collected."""
        items: list[Mapping[str, Any]] = []
        start_key: Mapping[str, Any] | None = None
        while True:
            page_limit = (
                QUERY_PAGE_SIZE if limit is None else min(QUERY_PAGE_SIZE, limit - len(items))
            )
            page: QueryInputTypeDef = {**params, "Limit": page_limit}
            if start_key is not None:
                page["ExclusiveStartKey"] = start_key
            try:
                resp = self._client.query(**page)
            except (ClientError, BotoCoreError) as exc:
                raise _store_error(op, exc) from exc
            items.extend(resp.get("Items", []))
            start_key = resp.get("LastEvaluatedKey")
            if start_key is None or (limit is not None and len(items) >= limit):
                return items if limit is None else items[:limit]

    @staticmethod
    def _approval(item: Mapping[str, Any]) -> Approval:
        try:
            return Approval.model_validate(_deserialize(item))
        except ValidationError as exc:
            raise StoreError(
                f"approval item failed validation: {exc.error_count()} errors"
            ) from exc

    @staticmethod
    def _event(item: Mapping[str, Any]) -> AuditEvent:
        try:
            return AuditEvent.model_validate(_deserialize(item))
        except ValidationError as exc:
            raise StoreError(f"audit item failed validation: {exc.error_count()} errors") from exc

"""DynamoDB access for the approvals, audit_log and spending tables.

approvals: PK approval_id; GSI by_status (status, created_at) for the pending queue.
audit_log: PK run_id, SK "<ts>#<event_id>"; sparse GSI by_object (object_ref, sk).
spending: PK pk. Item "switch" (enabled, changed_at); one item "day#<UTC date>" per day
(committed: micro-dollars, open: map of run id to its reserved amount).
See docs/specs/week0-scaffold.md for the full key design, and
docs/specs/spending-controls.md for spending.

Encoding rules:
- Top-level attributes whose value is None are omitted, never written as NULL, so an
  event with no object_ref stays out of the by_object GSI (a sparse index).
- Python floats are written as DynamoDB numbers via Decimal(str(value)).
- Numbers read back become `int` when integral and `float` otherwise, at any depth
  (so `version` is an int, and a payload value written as 2.0 comes back as 2).
- Nested None values (inside payload/detail) are kept as NULL and come back as None.

Approval status changes (decide, mark_*) are conditional UpdateItems on
(status, version): each bumps version by 1, so a caller holding an old version, or an
item that moved on, gets ConflictError instead of a silent overwrite.

Lost replies: botocore resends a request whose reply was lost, and the resend then fails
its condition because of our own first attempt. DynamoDB returns the stored item with that
failure, so we can tell it is ours:
- a status change stores a token unique to the call (`transition_id`). Same token -> ours.
  Never compare status or decided_by instead: two identical requests would both "win",
  and both would write to HubSpot.
- an insert has a ULID in its key, so a stored item equal to the one we sent is ours.
- a day's `open` map says whether a run's reservation was made (its run id is there) or
  settled (it is gone), so neither can change `committed` twice.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import ValidationError
from pydantic_core import PydanticSerializationError

from agent.config import Settings
from agent.errors import ConflictError, StoreError
from agent.ids import new_ulid, utc_iso
from agent.models import Approval, ApprovalStatus, AuditEvent
from agent.spending import DayStatus

if TYPE_CHECKING:
    from mypy_boto3_dynamodb import DynamoDBClient
    from mypy_boto3_dynamodb.type_defs import QueryInputTypeDef

log = logging.getLogger(__name__)

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "dynamodb"})
BY_STATUS_INDEX = "by_status"
BY_OBJECT_INDEX = "by_object"
SWITCH_KEY = "switch"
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


def _store_error(op: str, exc: Exception, conflict: str = "item already exists") -> StoreError:
    """Map a botocore error to StoreError. Only the error code/class goes in the message."""
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "Unknown")
        if code == "ConditionalCheckFailedException":
            return ConflictError(f"DynamoDB {op}: {conflict}")
        return StoreError(f"DynamoDB {op} failed: {code}")
    return StoreError(f"DynamoDB {op} failed: {type(exc).__name__}")


def _day_key(day: str) -> dict[str, Any]:
    return {"pk": {"S": f"day#{day}"}}


def _conflicting_item(exc: Exception) -> Mapping[str, Any] | None:
    """The stored item, if `exc` is a failed condition on an item that exists."""
    if not isinstance(exc, ClientError):
        return None
    response: Mapping[str, Any] = exc.response
    if response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
        return None
    return response.get("Item") or None


@dataclass(frozen=True)
class SwitchStatus:
    enabled: bool
    changed_at: str | None  # None: the record is missing, which means off


class Store:
    """Approval queue, audit log and spending record on DynamoDB (low-level client)."""

    def __init__(
        self,
        client: DynamoDBClient,
        approvals_table: str,
        audit_table: str,
        spending_table: str,
        *,
        new_token: Callable[[], str] = new_ulid,
    ) -> None:
        self._client = client
        self._approvals = approvals_table
        self._audit = audit_table
        self._spending = spending_table
        self._new_token = new_token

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
        return cls(client, s.approvals_table, s.audit_table, s.spending_table)

    # approvals

    def put_approval(self, approval: Approval) -> None:
        """Write a new approval. ConflictError if approval_id exists with other content."""
        self._insert(
            "put_approval",
            self._approvals,
            approval.model_dump(),
            "attribute_not_exists(approval_id)",
        )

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
        """Pending approvals, oldest created_at first, at most `limit`.

        A malformed item is logged and skipped, so one bad row cannot hide the queue.
        """
        if limit < 1:
            raise ValueError("limit must be >= 1")
        params: QueryInputTypeDef = {
            "TableName": self._approvals,
            "IndexName": BY_STATUS_INDEX,
            "KeyConditionExpression": "#n = :v",
            "ExpressionAttributeNames": {"#n": "status"},
            "ExpressionAttributeValues": {":v": {"S": "pending"}},
            "ScanIndexForward": True,
        }
        return self._query("list_pending", params, limit, self._approval_or_skip)

    def decide(
        self,
        approval_id: str,
        status: Literal["approved", "rejected"],
        decided_by: str,
        expected_version: int,
        reason: str | None = None,
        *,
        now: datetime | None = None,
    ) -> Approval:
        """pending -> approved | rejected. ConflictError if the item is missing, not
        pending, or not at `expected_version`."""
        if status not in ("approved", "rejected"):
            raise ValueError("a decision is 'approved' or 'rejected'")
        if not decided_by.strip():
            raise ValueError("decided_by must not be blank")
        decided_at = utc_iso(now if now is not None else datetime.now(UTC))
        return self._transition(
            "decide",
            approval_id,
            expected_version,
            to_status=status,
            condition="(#s = :from)",
            condition_values={":from": {"S": "pending"}},
            set_fields={"decided_by": decided_by, "decided_at": decided_at, "reason": reason},
        )

    def mark_executing(self, approval_id: str, expected_version: int) -> Approval:
        """approved -> executing. Set BEFORE any HubSpot write, so a retry never re-writes."""
        return self._transition(
            "mark_executing",
            approval_id,
            expected_version,
            to_status="executing",
            condition="(#s = :from)",
            condition_values={":from": {"S": "approved"}},
        )

    def mark_executed(
        self, approval_id: str, expected_version: int, result: Mapping[str, Any]
    ) -> Approval:
        """executing -> executed, or approved -> executed for draft_email only (nothing
        is written for a draft, so it has no executing step)."""
        return self._transition(
            "mark_executed",
            approval_id,
            expected_version,
            to_status="executed",
            condition="(#s = :executing OR (#s = :approved AND #t = :draft))",
            condition_names={"#t": "tool"},
            condition_values={
                ":executing": {"S": "executing"},
                ":approved": {"S": "approved"},
                ":draft": {"S": "draft_email"},
            },
            set_fields={"result": dict(result)},
        )

    def mark_failed(
        self,
        approval_id: str,
        expected_version: int,
        reason: str,
        result: Mapping[str, Any] | None = None,
    ) -> Approval:
        """executing -> failed, or approved -> failed (payload refused before any write)."""
        if not reason.strip():
            raise ValueError("a failure needs a reason")
        return self._transition(
            "mark_failed",
            approval_id,
            expected_version,
            to_status="failed",
            condition="(#s = :executing OR #s = :approved)",
            condition_values={":executing": {"S": "executing"}, ":approved": {"S": "approved"}},
            set_fields={"reason": reason, "result": None if result is None else dict(result)},
        )

    # audit log

    def append_event(self, event: AuditEvent) -> None:
        """Append one event. ConflictError if (run_id, sk) exists with other content."""
        self._insert(
            "append_event",
            self._audit,
            event.model_dump(),
            "attribute_not_exists(run_id) AND attribute_not_exists(sk)",
        )

    def events_for_run(self, run_id: str) -> list[AuditEvent]:
        """All events of one run, sk ascending."""
        params: QueryInputTypeDef = {
            "TableName": self._audit,
            "KeyConditionExpression": "#n = :v",
            "ExpressionAttributeNames": {"#n": "run_id"},
            "ExpressionAttributeValues": {":v": {"S": run_id}},
            "ScanIndexForward": True,
        }
        return self._query("events_for_run", params, None, self._event)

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
        return self._query("events_for_object", params, None, self._event)

    # spending (satisfies agent.spending.SpendStore)

    def switch_status(self) -> SwitchStatus:
        item = self._get_spending("switch_status", SWITCH_KEY)
        if item is None:
            return SwitchStatus(enabled=False, changed_at=None)
        # Anything but a stored true is off: a damaged record must not spend.
        return SwitchStatus(item.get("enabled") is True, str(item.get("changed_at")))

    def spending_enabled(self) -> bool:
        return self.switch_status().enabled

    def set_switch(self, enabled: bool, now: datetime) -> None:
        try:
            self._client.put_item(
                TableName=self._spending,
                Item=_serialize({"pk": SWITCH_KEY, "enabled": enabled, "changed_at": utc_iso(now)}),
            )
        except (ClientError, BotoCoreError) as exc:
            raise _store_error("set_switch", exc) from exc

    def reserve(self, day: str, run_id: str, amount: int, daily_limit: int) -> bool:
        """Take `amount` micro-dollars from the day for this run. False if it does not fit."""
        self._create_day(day)
        try:
            resp = self._client.update_item(
                TableName=self._spending,
                Key=_day_key(day),
                UpdateExpression="SET #c = #c + :amount, #o.#run = :amount",
                ConditionExpression=(
                    "#c <= :room AND attribute_exists(#o) AND attribute_not_exists(#o.#run)"
                ),
                ExpressionAttributeNames={"#c": "committed", "#o": "open", "#run": run_id},
                ExpressionAttributeValues={
                    ":amount": {"N": str(amount)},
                    ":room": {"N": str(daily_limit - amount)},
                },
                ReturnValues="ALL_NEW",
                ReturnValuesOnConditionCheckFailure="ALL_OLD",
            )
        except (ClientError, BotoCoreError) as exc:
            stored = _conflicting_item(exc)
            if stored is None:
                raise _store_error("reserve", exc) from exc
            # Our run already in `open`: this was a resend, and the first attempt got it.
            return run_id in self._day(day, _deserialize(stored)).open_runs
        status = self._day(day, _deserialize(resp.get("Attributes", {})))
        if status.committed_micro < amount:  # it was below zero before
            raise StoreError(f"the spending record of {day} is damaged")
        return True

    def _create_day(self, day: str) -> None:
        """Start the day's record at zero, unless there is one, however damaged."""
        try:
            self._client.put_item(
                TableName=self._spending,
                Item={**_day_key(day), "committed": {"N": "0"}, "open": {"M": {}}},
                ConditionExpression="attribute_not_exists(pk)",
            )
        except (ClientError, BotoCoreError) as exc:
            error = _store_error("reserve", exc)
            if not isinstance(error, ConflictError):
                raise error from exc

    def settle(self, day: str, run_id: str, reserved: int, actual: int) -> None:
        """Replace the run's reservation with its real cost, which may be higher."""
        try:
            self._client.update_item(
                TableName=self._spending,
                Key=_day_key(day),
                UpdateExpression="SET #c = #c - :unused REMOVE #o.#run",
                ConditionExpression="attribute_exists(#o.#run)",
                ExpressionAttributeNames={"#c": "committed", "#o": "open", "#run": run_id},
                ExpressionAttributeValues={":unused": {"N": str(reserved - actual)}},
                ReturnValuesOnConditionCheckFailure="ALL_OLD",
            )
        except (ClientError, BotoCoreError) as exc:
            # The day exists without our run: this was a resend, and the first attempt did it.
            if _conflicting_item(exc) is None:
                raise _store_error("settle", exc, conflict="no record of this day") from exc

    def day_status(self, day: str) -> DayStatus:
        item = self._get_spending("day_status", _day_key(day)["pk"]["S"])
        return DayStatus(day, 0, {}) if item is None else self._day(day, item)

    # helpers

    def _get_spending(self, op: str, pk: str) -> dict[str, Any] | None:
        try:
            resp = self._client.get_item(
                TableName=self._spending, Key={"pk": {"S": pk}}, ConsistentRead=True
            )
        except (ClientError, BotoCoreError) as exc:
            raise _store_error(op, exc) from exc
        item = resp.get("Item")
        return None if item is None else _deserialize(item)

    @staticmethod
    def _day(day: str, item: Mapping[str, Any]) -> DayStatus:
        committed, open_runs = item.get("committed"), item.get("open")
        if (
            type(committed) is not int
            or committed < 0
            or not isinstance(open_runs, dict)
            or any(type(amount) is not int for amount in open_runs.values())
        ):
            raise StoreError(f"the spending record of {day} is damaged")
        return DayStatus(day, committed, open_runs)

    def _insert(self, op: str, table: str, data: Mapping[str, Any], condition: str) -> None:
        """Conditional put. Finding exactly our own item already stored is success."""
        item = _serialize(data)
        try:
            self._client.put_item(
                TableName=table,
                Item=item,
                ConditionExpression=condition,
                ReturnValuesOnConditionCheckFailure="ALL_OLD",
            )
        except (ClientError, BotoCoreError) as exc:
            stored = _conflicting_item(exc)
            if stored is None or _deserialize(stored) != _deserialize(item):
                raise _store_error(op, exc) from exc

    def _transition(
        self,
        op: str,
        approval_id: str,
        expected_version: int,
        *,
        to_status: ApprovalStatus,
        condition: str,
        condition_values: Mapping[str, Any],
        condition_names: Mapping[str, str] | None = None,
        set_fields: Mapping[str, Any] | None = None,
    ) -> Approval:
        """One guarded status change: SET status, version + 1 and `set_fields` (None
        values skipped), only if the item exists, is at `expected_version` and matches
        `condition`. Returns the item as stored after the update."""
        token = self._new_token()  # one per call, so a botocore resend carries the same one
        if (
            type(expected_version) is not int  # bool is an int subclass; refuse it
            or expected_version < 1
        ):
            raise ValueError("expected_version must be an int >= 1")
        names: dict[str, str] = {
            "#s": "status",
            "#v": "version",
            "#tok": "transition_id",
            **(condition_names or {}),
        }
        values: dict[str, Any] = {
            ":to": {"S": to_status},
            ":one": {"N": "1"},
            ":ver": {"N": str(expected_version)},
            ":tok": {"S": token},
            **condition_values,
        }
        sets = ["#s = :to", "#v = #v + :one", "#tok = :tok"]
        fields = {k: v for k, v in (set_fields or {}).items() if v is not None}
        try:
            for i, (name, value) in enumerate(fields.items()):
                names[f"#f{i}"] = name
                values[f":f{i}"] = _serializer.serialize(_to_dynamo(value))
                sets.append(f"#f{i} = :f{i}")
        except (TypeError, ArithmeticError) as exc:
            raise StoreError(f"cannot encode item for DynamoDB: {type(exc).__name__}") from exc
        try:
            resp = self._client.update_item(
                TableName=self._approvals,
                Key={"approval_id": {"S": approval_id}},
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression=(
                    "attribute_exists(approval_id) AND #v = :ver AND " + condition
                ),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ReturnValues="ALL_NEW",
                ReturnValuesOnConditionCheckFailure="ALL_OLD",
            )
        except (ClientError, BotoCoreError) as exc:
            stored = _conflicting_item(exc)
            if stored is not None and stored.get("transition_id") == {"S": token}:
                return self._approval(stored)
            raise _store_error(
                op, exc, conflict="condition failed (status or version changed)"
            ) from exc
        attributes = resp.get("Attributes")
        if not attributes:
            raise StoreError(f"DynamoDB {op}: no item returned")
        return self._approval(attributes)

    def _query[T](
        self,
        op: str,
        params: QueryInputTypeDef,
        limit: int | None,
        parse: Callable[[Mapping[str, Any]], T | None],
    ) -> list[T]:
        """Run a Query, following LastEvaluatedKey; stop once `limit` items are collected.
        Items that `parse` maps to None are left out and do not count."""
        items: list[T] = []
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
            parsed = (parse(i) for i in resp.get("Items", []))
            items.extend(p for p in parsed if p is not None)
            start_key = resp.get("LastEvaluatedKey")
            if start_key is None or (limit is not None and len(items) >= limit):
                return items if limit is None else items[:limit]

    @staticmethod
    def _approval(item: Mapping[str, Any]) -> Approval:
        try:
            approval = Approval.model_validate(_deserialize(item))
            approval.model_dump_json()  # a binary value validates but cannot be shown
        except ValidationError as exc:
            raise StoreError(
                f"approval item failed validation: {exc.error_count()} errors"
            ) from exc
        except PydanticSerializationError as exc:
            raise StoreError("approval item is not JSON-serializable") from exc
        return approval

    @classmethod
    def _approval_or_skip(cls, item: Mapping[str, Any]) -> Approval | None:
        try:
            return cls._approval(item)
        except StoreError as exc:
            log.error("skipping approval %r: %s", item.get("approval_id"), exc)
            return None

    @staticmethod
    def _event(item: Mapping[str, Any]) -> AuditEvent:
        try:
            return AuditEvent.model_validate(_deserialize(item))
        except ValidationError as exc:
            raise StoreError(f"audit item failed validation: {exc.error_count()} errors") from exc

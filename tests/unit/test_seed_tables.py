"""Table definitions and seed logic, with no AWS and no sleeping."""

from typing import Any

import boto3
import httpx
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from scripts import seed


class FakeWaiter:
    def __init__(self) -> None:
        self.waited: list[str] = []

    def wait(self, **kwargs):
        self.waited.append(kwargs["TableName"])


class FakeClient:
    def __init__(self, tables=(), fail_times=0) -> None:
        self.tables = list(tables)
        self.created: list[str] = []
        self.fail_times = fail_times
        self.list_calls = 0
        self.waiter = FakeWaiter()
        self.puts: list[dict[str, Any]] = []
        self.put_error: str | None = None

    def list_tables(self):
        self.list_calls += 1
        if self.list_calls <= self.fail_times:
            raise EndpointConnectionError(endpoint_url="http://localhost:8000")
        return {"TableNames": list(self.tables)}

    def create_table(self, **kwargs):
        self.created.append(kwargs["TableName"])
        self.tables.append(kwargs["TableName"])

    def put_item(self, **kwargs):
        self.puts.append(kwargs)
        if self.put_error is not None:
            raise ClientError({"Error": {"Code": self.put_error}}, "PutItem")

    def get_waiter(self, waiter_name):
        assert waiter_name == "table_exists"
        return self.waiter


def test_approvals_key_is_approval_id():
    spec = seed.approvals_table_spec("approvals")
    assert spec["TableName"] == "approvals"
    assert spec["KeySchema"] == [{"AttributeName": "approval_id", "KeyType": "HASH"}]


def test_approvals_by_status_gsi_keys_status_then_created_at():
    (gsi,) = seed.approvals_table_spec("approvals")["GlobalSecondaryIndexes"]
    assert gsi["IndexName"] == "by_status"
    assert gsi["KeySchema"] == [
        {"AttributeName": "status", "KeyType": "HASH"},
        {"AttributeName": "created_at", "KeyType": "RANGE"},
    ]
    assert gsi["Projection"] == {"ProjectionType": "ALL"}


def test_audit_key_is_run_id_and_sk():
    spec = seed.audit_table_spec("audit_log")
    assert spec["TableName"] == "audit_log"
    assert spec["KeySchema"] == [
        {"AttributeName": "run_id", "KeyType": "HASH"},
        {"AttributeName": "sk", "KeyType": "RANGE"},
    ]


def test_audit_by_object_gsi_keys_object_ref_then_sk():
    (gsi,) = seed.audit_table_spec("audit_log")["GlobalSecondaryIndexes"]
    assert gsi["IndexName"] == "by_object"
    assert gsi["KeySchema"] == [
        {"AttributeName": "object_ref", "KeyType": "HASH"},
        {"AttributeName": "sk", "KeyType": "RANGE"},
    ]
    assert gsi["Projection"] == {"ProjectionType": "ALL"}


def test_both_tables_are_pay_per_request():
    assert seed.approvals_table_spec("a")["BillingMode"] == "PAY_PER_REQUEST"
    assert seed.audit_table_spec("b")["BillingMode"] == "PAY_PER_REQUEST"


def test_approvals_attribute_definitions_are_exactly_key_attributes():
    defs = seed.approvals_table_spec("a")["AttributeDefinitions"]
    assert {d["AttributeName"]: d["AttributeType"] for d in defs} == {
        "approval_id": "S",
        "status": "S",
        "created_at": "S",
    }
    assert len(defs) == 3


def test_audit_attribute_definitions_are_exactly_key_attributes():
    defs = seed.audit_table_spec("b")["AttributeDefinitions"]
    assert {d["AttributeName"]: d["AttributeType"] for d in defs} == {
        "run_id": "S",
        "sk": "S",
        "object_ref": "S",
    }
    assert len(defs) == 3


def test_spending_table_has_one_key_and_no_index():
    assert seed.spending_table_spec("spending") == {
        "TableName": "spending",
        "BillingMode": "PAY_PER_REQUEST",
        "AttributeDefinitions": [{"AttributeName": "pk", "AttributeType": "S"}],
        "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}],
    }


def test_missing_switch_is_created_on_and_never_overwrites():
    client = FakeClient()
    assert seed.ensure_switch(client, "spending") == "created"
    [put] = client.puts
    assert put["Item"]["enabled"] == {"BOOL": True}
    assert put["ConditionExpression"] == "attribute_not_exists(pk)"


def test_existing_switch_is_left_alone():
    client = FakeClient()
    client.put_error = "ConditionalCheckFailedException"
    assert seed.ensure_switch(client, "spending") == "exists"


def test_other_errors_on_the_switch_are_raised():
    client = FakeClient()
    client.put_error = "ResourceNotFoundException"
    with pytest.raises(ClientError):
        seed.ensure_switch(client, "spending")


def test_ensure_table_creates_missing_table_and_waits_for_active():
    client = FakeClient()
    assert seed.ensure_table(client, seed.approvals_table_spec("approvals")) == "created"
    assert client.created == ["approvals"]
    assert client.waiter.waited == ["approvals"]


def test_ensure_table_leaves_existing_table_alone():
    client = FakeClient(tables=["audit_log"])
    assert seed.ensure_table(client, seed.audit_table_spec("audit_log")) == "exists"
    assert client.created == []


def test_wait_for_dynamo_gives_up_after_n_attempts():
    client = FakeClient(fail_times=100)
    sleeps: list[float] = []
    assert seed.wait_for_dynamo(client, attempts=3, sleep=sleeps.append) is False
    assert client.list_calls == 3
    assert sleeps == [1.0, 1.0]


def test_wait_for_dynamo_gives_up_at_deadline_even_with_attempts_left():
    client = FakeClient(fail_times=100)
    ticks = iter([0.0, 10.0, 20.0, 31.0, 40.0])
    assert (
        seed.wait_for_dynamo(
            client, attempts=30, sleep=lambda _s: None, monotonic=lambda: next(ticks)
        )
        is False
    )
    assert client.list_calls == 3


def test_client_config_fails_fast_on_closed_port():
    options = vars(seed.client_config())  # botocore's stubs don't declare these attributes
    assert options["connect_timeout"] <= 2
    assert options["retries"] == {"max_attempts": 1, "mode": "standard"}


def test_wait_for_dynamo_succeeds_once_reachable():
    client = FakeClient(fail_times=2)
    sleeps: list[float] = []
    assert seed.wait_for_dynamo(client, attempts=5, sleep=sleeps.append) is True
    assert client.list_calls == 3


def test_main_reports_unreachable_dynamo(monkeypatch, capsys):
    monkeypatch.setenv("DYNAMODB_ENDPOINT", "http://localhost:9999")
    monkeypatch.setattr(boto3, "client", lambda *a, **k: FakeClient(fail_times=100))
    assert seed.main(sleep=lambda _s: None) == 1
    assert (
        "DynamoDB not reachable at http://localhost:9999: is docker compose up?"
        in capsys.readouterr().out
    )


def test_main_fails_when_mock_reset_fails(monkeypatch, capsys):
    monkeypatch.setattr(boto3, "client", lambda *a, **k: FakeClient())

    def refuse(*a, **k):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "post", refuse)
    assert seed.main(sleep=lambda _s: None) == 1
    assert "mock HubSpot reset failed" in capsys.readouterr().out


def test_main_creates_every_table_and_prints_mock_counts(monkeypatch, capsys):
    monkeypatch.delenv("APPROVALS_TABLE", raising=False)
    monkeypatch.delenv("AUDIT_TABLE", raising=False)
    monkeypatch.delenv("SPENDING_TABLE", raising=False)
    client = FakeClient()
    monkeypatch.setattr(boto3, "client", lambda *a, **k: client)
    request = httpx.Request("POST", "http://localhost:8081/_mock/reset")
    monkeypatch.setattr(
        httpx,
        "post",
        lambda *a, **k: httpx.Response(200, json={"deals": 3}, request=request),
    )
    assert seed.main(sleep=lambda _s: None) == 0
    assert client.created == ["approvals", "audit_log", "spending"]
    assert "mock HubSpot reset: {'deals': 3}" in capsys.readouterr().out


def test_config_defaults(monkeypatch):
    for var in (
        "DYNAMODB_ENDPOINT",
        "AWS_REGION",
        "APPROVALS_TABLE",
        "AUDIT_TABLE",
        "SPENDING_TABLE",
        "MOCK_HUBSPOT_URL",
    ):
        monkeypatch.delenv(var, raising=False)
    assert seed.load_config() == seed.Config(
        dynamodb_endpoint="http://localhost:8000",
        region="us-east-1",
        approvals_table="approvals",
        audit_table="audit_log",
        spending_table="spending",
        mock_hubspot_url="http://localhost:8081",
    )


def test_config_env_overrides(monkeypatch):
    monkeypatch.setenv("DYNAMODB_ENDPOINT", "http://dynamodb:8000")
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    monkeypatch.setenv("APPROVALS_TABLE", "ap2")
    monkeypatch.setenv("AUDIT_TABLE", "au2")
    monkeypatch.setenv("SPENDING_TABLE", "sp2")
    monkeypatch.setenv("MOCK_HUBSPOT_URL", "http://mock:8081")
    assert seed.load_config() == seed.Config(
        dynamodb_endpoint="http://dynamodb:8000",
        region="eu-west-1",
        approvals_table="ap2",
        audit_table="au2",
        spending_table="sp2",
        mock_hubspot_url="http://mock:8081",
    )


def test_local_endpoint_without_credentials_gets_dummy_keys():
    cfg = seed.load_config({"DYNAMODB_ENDPOINT": "http://dynamodb:8000"})
    kwargs = seed.client_kwargs(cfg, env={})
    assert kwargs["aws_access_key_id"] == "local"
    assert kwargs["aws_secret_access_key"] == "local"


def test_remote_endpoint_never_gets_dummy_keys():
    cfg = seed.load_config({"DYNAMODB_ENDPOINT": "https://dynamodb.us-east-1.amazonaws.com"})
    kwargs = seed.client_kwargs(cfg, env={})
    assert "aws_access_key_id" not in kwargs

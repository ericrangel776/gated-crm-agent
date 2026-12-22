"""HubSpotWriter: the only code that writes to HubSpot (create note, patch deal).

Against the real mock app (TestClient) for behavior, and httpx.MockTransport for the
exact requests, input guards and error handling.
"""

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from agent.config import Settings
from agent.errors import ConfigError, HubSpotError, NotFoundError
from agent.hubspot import HubSpotClient, HubSpotWriter
from mock_hubspot.app import create_app
from mock_hubspot.store import DEFAULT_FIXTURE

TOKEN = "test-token"
SECRET = "pat-na1-very-secret-value"
TS = "2026-12-21T16:00:00.250Z"
AGENT_DIR = Path(__file__).resolve().parents[2] / "agent"


@pytest.fixture
def mock_http(pinned_clock: Callable[[], datetime]) -> TestClient:
    return TestClient(
        create_app(DEFAULT_FIXTURE, clock=pinned_clock),
        base_url="http://testserver",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )


@pytest.fixture
def writer(mock_http: TestClient) -> HubSpotWriter:
    return HubSpotWriter(mock_http)


@pytest.fixture
def reader(mock_http: TestClient) -> HubSpotClient:
    return HubSpotClient(mock_http)


def mock_writer(
    handler: Callable[[httpx.Request], httpx.Response],
    seen: list[httpx.Request] | None = None,
) -> HubSpotWriter:
    def record(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return handler(request)

    http = httpx.Client(
        transport=httpx.MockTransport(record),
        base_url="http://hubspot.test",
        headers={"Authorization": f"Bearer {SECRET}"},
    )
    return HubSpotWriter(http)


def _never(_: httpx.Request) -> httpx.Response:
    raise AssertionError("no request expected")


def settings(token: str) -> Settings:
    return Settings(
        hubspot_base_url="http://hubspot.test",
        hubspot_token=token,
        dynamodb_endpoint="http://localhost:8000",
        region="us-east-1",
        approvals_table="approvals",
        audit_table="audit_log",
    )


# ------------------------------------------------------------ against the mock


def test_create_note_on_deal_is_readable_and_associated(
    writer: HubSpotWriter, reader: HubSpotClient
) -> None:
    note_id = writer.create_note(
        "Called, wants Q1 pricing", deal_id="1001", contact_id=None, timestamp=TS
    )
    note = reader.get_object("notes", note_id, properties=["hs_note_body", "hs_timestamp"])
    assert note["properties"]["hs_note_body"] == "Called, wants Q1 pricing"
    assert note_id in reader.associated_ids("deals", "1001", "notes")


def test_create_note_on_deal_and_contact_associates_both(
    writer: HubSpotWriter, reader: HubSpotClient
) -> None:
    contact_id = reader.associated_ids("deals", "1001", "contacts")[0]
    note_id = writer.create_note("hi", deal_id="1001", contact_id=contact_id, timestamp=TS)
    assert note_id in reader.associated_ids("deals", "1001", "notes")
    assert note_id in reader.associated_ids("contacts", contact_id, "notes")


def test_create_note_on_missing_target_is_hubspot_error(writer: HubSpotWriter) -> None:
    with pytest.raises(HubSpotError):
        writer.create_note("hi", deal_id="99999999", contact_id=None, timestamp=TS)


def test_update_deal_changes_only_given_properties(
    writer: HubSpotWriter, reader: HubSpotClient
) -> None:
    before = reader.get_object("deals", "1001", properties=["dealname", "amount"])["properties"]
    written = writer.update_deal("1001", {"amount": "9100.50"})
    assert written == {"amount": "9100.50"}
    after = reader.get_object("deals", "1001", properties=["dealname", "amount"])["properties"]
    assert after == {**before, "amount": "9100.50"}


def test_update_unknown_deal_is_not_found(writer: HubSpotWriter) -> None:
    with pytest.raises(NotFoundError):
        writer.update_deal("99999999", {"amount": "1"})


# ------------------------------------------------------------ exact requests


def test_create_note_sends_one_post_with_body_timestamp_and_association_types() -> None:
    seen: list[httpx.Request] = []
    w = mock_writer(lambda _: httpx.Response(201, json={"id": "4001", "properties": {}}), seen)
    assert w.create_note("hi", deal_id="1001", contact_id="2001", timestamp=TS) == "4001"
    assert [(r.method, r.url.path) for r in seen] == [("POST", "/crm/v3/objects/notes")]
    assert json.loads(seen[0].content) == {
        "properties": {"hs_note_body": "hi", "hs_timestamp": TS},
        "associations": [
            {
                "to": {"id": "1001"},
                "types": [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 214}],
            },
            {
                "to": {"id": "2001"},
                "types": [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 202}],
            },
        ],
    }


def test_create_note_contact_only_sends_one_association() -> None:
    seen: list[httpx.Request] = []
    w = mock_writer(lambda _: httpx.Response(201, json={"id": "4001", "properties": {}}), seen)
    w.create_note("hi", deal_id=None, contact_id="2001", timestamp=TS)
    body = json.loads(seen[0].content)
    assert [a["types"][0]["associationTypeId"] for a in body["associations"]] == [202]


def test_update_deal_sends_one_patch_with_exactly_the_properties() -> None:
    seen: list[httpx.Request] = []
    w = mock_writer(
        lambda _: httpx.Response(
            200, json={"id": "1001", "properties": {"amount": "5", "dealstage": "closedwon"}}
        ),
        seen,
    )
    w.update_deal("1001", {"amount": "5", "dealstage": "closedwon"})
    assert [(r.method, r.url.path) for r in seen] == [("PATCH", "/crm/v3/objects/deals/1001")]
    assert json.loads(seen[0].content) == {"properties": {"amount": "5", "dealstage": "closedwon"}}


# ------------------------------------------------------------ guards (no request sent)


def test_create_note_needs_a_target() -> None:
    with pytest.raises(ValueError):
        mock_writer(_never).create_note("hi", deal_id=None, contact_id=None, timestamp=TS)


@pytest.mark.parametrize("body", ["", "   "])
def test_create_note_needs_a_body(body: str) -> None:
    with pytest.raises(ValueError):
        mock_writer(_never).create_note(body, deal_id="1001", contact_id=None, timestamp=TS)


@pytest.mark.parametrize("ts", ["", "yesterday", "2026-12-21"])
def test_create_note_needs_a_utc_timestamp(ts: str) -> None:
    with pytest.raises(ValueError):
        mock_writer(_never).create_note("hi", deal_id="1001", contact_id=None, timestamp=ts)


@pytest.mark.parametrize("bad_id", ["", "abc", "1/2", "../1", "١٢"])
def test_bad_ids_refused(bad_id: str) -> None:
    w = mock_writer(_never)
    with pytest.raises(ValueError):
        w.create_note("hi", deal_id=bad_id, contact_id=None, timestamp=TS)
    with pytest.raises(ValueError):
        w.create_note("hi", deal_id=None, contact_id=bad_id, timestamp=TS)
    with pytest.raises(ValueError):
        w.update_deal(bad_id, {"amount": "1"})


def test_update_deal_needs_properties() -> None:
    with pytest.raises(ValueError):
        mock_writer(_never).update_deal("1001", {})


@pytest.mark.parametrize("name", ["hubspot_owner_id", "pipeline", "hs_object_id", "AMOUNT"])
def test_update_deal_refuses_properties_outside_the_allowlist(name: str) -> None:
    with pytest.raises(ValueError):
        mock_writer(_never).update_deal("1001", {name: "x"})


@pytest.mark.parametrize("value", [5, None, True, ["1"]])
def test_update_deal_refuses_non_string_values(value: object) -> None:
    with pytest.raises(ValueError):
        mock_writer(_never).update_deal("1001", {"amount": value})  # type: ignore[dict-item]


# ------------------------------------------------------------ response and errors


@pytest.mark.parametrize("body", [{}, {"id": 4001.5}, {"id": "abc"}, {"id": ""}, {"id": True}])
def test_create_note_without_numeric_id_in_response_is_malformed(body: dict[str, object]) -> None:
    w = mock_writer(lambda _: httpx.Response(201, json=body))
    with pytest.raises(HubSpotError) as info:
        w.create_note("hi", deal_id="1001", contact_id=None, timestamp=TS)
    assert info.value.category == "MALFORMED_RESPONSE"


def test_create_note_accepts_integer_id() -> None:
    w = mock_writer(lambda _: httpx.Response(201, json={"id": 4001}))
    assert w.create_note("hi", deal_id="1001", contact_id=None, timestamp=TS) == "4001"


def test_update_deal_response_without_properties_is_malformed() -> None:
    w = mock_writer(lambda _: httpx.Response(200, json={"id": "1001"}))
    with pytest.raises(HubSpotError) as info:
        w.update_deal("1001", {"amount": "1"})
    assert info.value.category == "MALFORMED_RESPONSE"


def test_writer_errors_redact_the_token() -> None:
    w = mock_writer(
        lambda _: httpx.Response(500, json={"category": "X", "message": f"bad token {SECRET}"})
    )
    with pytest.raises(HubSpotError) as info:
        w.update_deal("1001", {"amount": "1"})
    assert SECRET not in str(info.value)
    assert SECRET not in info.value.message


def test_writer_transport_error_is_network() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused {SECRET}", request=request)

    with pytest.raises(HubSpotError) as info:
        mock_writer(boom).update_deal("1001", {"amount": "1"})
    assert info.value.status == 0
    assert info.value.category == "NETWORK"
    assert SECRET not in info.value.message


# ------------------------------------------------------------ surface and wiring


def test_writer_public_surface_is_exactly_two_writes() -> None:
    public = {name for name in vars(HubSpotWriter) if not name.startswith("_")}
    assert public == {"from_settings", "create_note", "update_deal", "close"}


def test_no_delete_or_send_anywhere_on_either_client() -> None:
    names = {n.lower() for cls in (HubSpotClient, HubSpotWriter) for n in dir(cls)}
    for word in ("delete", "archive", "remove", "send_email", "email", "merge", "batch"):
        assert not any(word in n for n in names), word


def test_reader_still_has_no_write_methods() -> None:
    assert not hasattr(HubSpotClient, "create_note")
    assert not hasattr(HubSpotClient, "update_deal")


def test_only_hubspot_and_executor_modules_mention_the_writer() -> None:
    mentions = sorted(
        p.name for p in AGENT_DIR.glob("*.py") if "HubSpotWriter" in p.read_text(encoding="utf-8")
    )
    assert set(mentions) <= {"hubspot.py", "executor.py"}, mentions


@pytest.mark.parametrize("token", ["", "   "])
def test_writer_from_settings_rejects_empty_token(token: str) -> None:
    with pytest.raises(ConfigError):
        HubSpotWriter.from_settings(settings(token))


def test_writer_from_settings_configures_base_url_auth_and_timeout() -> None:
    w = HubSpotWriter.from_settings(settings(SECRET))
    try:
        assert str(w._http.base_url) == "http://hubspot.test"
        assert w._http.headers["Authorization"] == f"Bearer {SECRET}"
        assert w._http.timeout == httpx.Timeout(10.0)
    finally:
        w.close()

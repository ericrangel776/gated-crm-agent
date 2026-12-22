"""HubSpotClient against the real mock app (TestClient) and httpx.MockTransport edge cases."""

from collections.abc import Callable
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from agent.config import Settings
from agent.errors import ConfigError, HubSpotError, NotFoundError
from agent.hubspot import HubSpotClient
from mock_hubspot.app import create_app
from mock_hubspot.store import DEFAULT_FIXTURE

TOKEN = "test-token"
SECRET = "pat-na1-very-secret-value"


@pytest.fixture
def hubspot(pinned_clock: Callable[[], datetime]) -> HubSpotClient:
    http = TestClient(
        create_app(DEFAULT_FIXTURE, clock=pinned_clock),
        base_url="http://testserver",
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    return HubSpotClient(http)


def mock_client(
    handler: Callable[[httpx.Request], httpx.Response],
    seen: list[httpx.Request] | None = None,
) -> HubSpotClient:
    """A client over httpx.MockTransport; every request is appended to `seen`."""

    def record(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return handler(request)

    http = httpx.Client(
        transport=httpx.MockTransport(record),
        base_url="http://hubspot.test",
        headers={"Authorization": f"Bearer {SECRET}"},
    )
    return HubSpotClient(http)


def settings(token: str) -> Settings:
    return Settings(
        hubspot_base_url="http://hubspot.test",
        hubspot_token=token,
        dynamodb_endpoint="http://localhost:8000",
        region="us-east-1",
        approvals_table="approvals",
        audit_table="audit_log",
    )


# ------------------------------------------------------------ reads against the mock


def test_get_deal_returns_requested_properties(hubspot):
    deal = hubspot.get_object("deals", "1001", properties=["dealname", "amount"])
    assert deal["id"] == "1001"
    assert deal["properties"] == {
        "dealname": "Harborpoint - Dock Safety Gear Restock",
        "amount": "8400",
    }


def test_get_deal_inlines_contact_associations(hubspot):
    deal = hubspot.get_object("deals", "1002", associations=["contacts"])
    ids = [r["id"] for r in deal["associations"]["contacts"]["results"]]
    assert ids == ["2004", "2005"]


def test_search_applies_filter(hubspot):
    body = {
        "filterGroups": [
            {"filters": [{"propertyName": "dealstage", "operator": "EQ", "value": "closedwon"}]}
        ]
    }
    page = hubspot.search("deals", body)
    assert page["total"] == 3
    assert all(r["properties"]["dealstage"] == "closedwon" for r in page["results"])


def test_search_pages_with_after(hubspot):
    first = hubspot.search("deals", {"limit": 5})
    second = hubspot.search("deals", {"limit": 5, "after": first["paging"]["next"]["after"]})
    first_ids = [r["id"] for r in first["results"]]
    second_ids = [r["id"] for r in second["results"]]
    assert len(second_ids) == 5
    assert not set(first_ids) & set(second_ids)


def test_associated_ids_deal_to_notes_are_strings(hubspot):
    assert hubspot.associated_ids("deals", "1002", "notes") == ["3002", "3003"]


def test_associated_ids_follows_v4_paging():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("after") == "2":
            return httpx.Response(200, json={"results": [{"toObjectId": 3}]})
        return httpx.Response(
            200,
            json={
                "results": [{"toObjectId": 1}, {"toObjectId": 2}],
                "paging": {"next": {"after": "2"}},
            },
        )

    assert mock_client(handler).associated_ids("deals", "1", "notes") == ["1", "2", "3"]


# ------------------------------------------------------------ errors


def test_unknown_id_raises_not_found(hubspot):
    with pytest.raises(NotFoundError) as exc:
        hubspot.get_object("deals", "9999")
    assert exc.value.status == 404
    assert exc.value.category == "OBJECT_NOT_FOUND"


def test_missing_auth_raises_hubspot_error_with_category(pinned_clock):
    http = TestClient(create_app(DEFAULT_FIXTURE, clock=pinned_clock), base_url="http://testserver")
    with pytest.raises(HubSpotError) as exc:
        HubSpotClient(http).get_object("deals", "1001")
    assert exc.value.status == 401
    assert exc.value.category == "INVALID_AUTHENTICATION"
    assert not isinstance(exc.value, NotFoundError)


def test_validation_error_keeps_hubspot_message(hubspot):
    with pytest.raises(HubSpotError) as exc:
        hubspot.search("deals", {"limit": 0})
    assert exc.value.status == 400
    assert exc.value.category == "VALIDATION_ERROR"
    assert "limit" in exc.value.message


@pytest.mark.parametrize("bad_id", ["12a", "١٢", "", "1/2", "../1"])
def test_bad_object_id_raises_value_error_before_any_request(bad_id):
    seen: list[httpx.Request] = []
    client = mock_client(lambda _: httpx.Response(200, json={}), seen)
    with pytest.raises(ValueError):
        client.get_object("deals", bad_id)
    with pytest.raises(ValueError):
        client.associated_ids("deals", bad_id, "notes")
    assert seen == []


def test_unknown_object_type_raises_value_error_before_any_request():
    seen: list[httpx.Request] = []
    client = mock_client(lambda _: httpx.Response(200, json={}), seen)
    with pytest.raises(ValueError):
        client.search("companies", {})  # type: ignore[arg-type]
    assert seen == []


def test_non_json_error_body_is_unknown_with_truncated_text():
    client = mock_client(lambda _: httpx.Response(502, text="<html>" + "x" * 500))
    with pytest.raises(HubSpotError) as exc:
        client.get_object("deals", "1")
    assert exc.value.status == 502
    assert exc.value.category == "UNKNOWN"
    assert exc.value.message == ("<html>" + "x" * 500)[:200]


def test_transport_error_is_network_with_status_zero():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(HubSpotError) as exc:
        mock_client(handler).get_object("deals", "1")
    assert exc.value.status == 0
    assert exc.value.category == "NETWORK"


def test_token_echoed_in_error_body_is_redacted():
    body = {"status": "error", "category": "INVALID_AUTHENTICATION", "message": f"bad {SECRET}"}
    client = mock_client(lambda _: httpx.Response(401, json=body))
    with pytest.raises(HubSpotError) as exc:
        client.get_object("deals", "1")
    assert SECRET not in str(exc.value)
    assert SECRET not in exc.value.message


def test_token_in_transport_error_is_redacted():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timed out with {SECRET}", request=request)

    with pytest.raises(HubSpotError) as exc:
        mock_client(handler).search("deals", {})
    assert SECRET not in str(exc.value)


def test_token_not_in_non_json_error_text():
    client = mock_client(lambda _: httpx.Response(500, text=f"Authorization: Bearer {SECRET}"))
    with pytest.raises(HubSpotError) as exc:
        client.get_object("deals", "1")
    assert SECRET not in str(exc.value)


# ------------------------------------------------------------ read-only surface


def test_only_get_and_search_post_are_sent():
    seen: list[httpx.Request] = []
    # A well-formed body for every path: objects need a properties map, pages a results list.
    body = {"id": "1", "properties": {}, "results": []}
    client = mock_client(lambda _: httpx.Response(200, json=body), seen)
    client.get_object("deals", "1")
    client.search("deals", {})
    client.associated_ids("deals", "1", "notes")
    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", "/crm/v3/objects/deals/1"),
        ("POST", "/crm/v3/objects/deals/search"),
        ("GET", "/crm/v4/objects/deals/1/associations/notes"),
    ]


def test_public_surface_has_no_write_methods():
    public = {name for name in vars(HubSpotClient) if not name.startswith("_")}
    assert public == {"from_settings", "get_object", "search", "associated_ids", "close"}


# ------------------------------------------------------------ from_settings


@pytest.mark.parametrize("token", ["", "   "])
def test_from_settings_rejects_empty_token(token):
    with pytest.raises(ConfigError):
        HubSpotClient.from_settings(settings(token))


def test_from_settings_configures_base_url_auth_and_timeout():
    client = HubSpotClient.from_settings(settings(SECRET))
    try:
        http = client._http
        assert str(http.base_url) == "http://hubspot.test"
        assert http.headers["Authorization"] == f"Bearer {SECRET}"
        assert http.timeout == httpx.Timeout(10.0)
    finally:
        client.close()


def test_close_closes_the_http_client():
    http = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200)))
    HubSpotClient(http).close()
    assert http.is_closed

"""Mock HubSpot v3 object reads over HTTP: shapes, defaults, paging, auth, errors."""

import re

import pytest
from fastapi.testclient import TestClient

from mock_hubspot.app import create_app
from mock_hubspot.store import DEFAULT_FIXTURE

UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")

DEAL_DEFAULTS = {
    "dealname",
    "amount",
    "dealstage",
    "closedate",
    "pipeline",
    "createdate",
    "hs_lastmodifieddate",
    "hs_object_id",
}


def assert_error(response, status, category):
    assert response.status_code == status
    body = response.json()
    assert set(body) == {"status", "message", "correlationId", "category"}
    assert body["status"] == "error"
    assert body["category"] == category
    assert isinstance(body["message"], str) and body["message"]
    assert UUID4.match(body["correlationId"])


# ------------------------------------------------------------ object shape


def test_get_deal_returns_hubspot_object_shape(client):
    body = client.get("/crm/v3/objects/deals/1001").json()
    assert set(body) == {"id", "properties", "createdAt", "updatedAt", "archived"}
    assert body["id"] == "1001"
    assert body["archived"] is False
    assert body["createdAt"] == "2026-11-11T12:00:00.000Z"  # 20 days before pinned now
    assert body["updatedAt"] == "2026-11-26T12:00:00.000Z"  # 5 days before pinned now
    props = body["properties"]
    assert props["dealname"] == "Harborpoint - Dock Safety Gear Restock"
    assert props["amount"] == "8400"
    assert props["dealstage"] == "appointmentscheduled"
    assert props["pipeline"] == "default"
    assert props["closedate"] == "2027-01-30T12:00:00.000Z"
    assert props["createdate"] == body["createdAt"]
    assert props["hs_lastmodifieddate"] == body["updatedAt"]
    assert props["hs_object_id"] == "1001"


def test_all_property_values_are_strings(client):
    body = client.get("/crm/v3/objects/deals", params={"limit": 100}).json()
    for deal in body["results"]:
        assert all(isinstance(v, str) for v in deal["properties"].values())


def test_deal_default_properties_are_the_spec_set(client):
    props = client.get("/crm/v3/objects/deals/1001").json()["properties"]
    assert set(props) == DEAL_DEFAULTS


def test_contact_default_properties_are_the_spec_set(client):
    props = client.get("/crm/v3/objects/contacts/2001").json()["properties"]
    assert set(props) == {
        "firstname",
        "lastname",
        "email",
        "createdate",
        "lastmodifieddate",
        "hs_object_id",
    }


def test_note_default_properties_are_the_spec_set(client):
    props = client.get("/crm/v3/objects/notes/3001").json()["properties"]
    assert set(props) == {"hs_note_body", "hs_timestamp", "hs_object_id"}


def test_properties_param_selects_only_requested_properties(client):
    response = client.get("/crm/v3/objects/contacts/2001", params={"properties": "phone,jobtitle"})
    assert response.json()["properties"] == {
        "phone": "555-0101",
        "jobtitle": "Operations Manager",
    }


def test_properties_param_may_be_repeated(client):
    response = client.get(
        "/crm/v3/objects/contacts/2001", params=[("properties", "phone"), ("properties", "email")]
    )
    assert response.json()["properties"] == {
        "phone": "555-0101",
        "email": "dana.ortiz@harborpoint.example",
    }


def test_requested_property_missing_on_object_is_omitted_not_null(client):
    response = client.get("/crm/v3/objects/deals/1001", params={"properties": "dealname,nope"})
    assert response.json()["properties"] == {"dealname": "Harborpoint - Dock Safety Gear Restock"}


# ------------------------------------------------------------ inline associations


def test_inline_associations_follow_hubspot_v3_shape(client):
    body = client.get("/crm/v3/objects/deals/1002", params={"associations": "contacts"}).json()
    assert body["associations"] == {
        "contacts": {
            "results": [
                {"id": "2004", "type": "deal_to_contact"},
                {"id": "2005", "type": "deal_to_contact"},
            ]
        }
    }


def test_inline_associations_accept_several_types(client):
    params = {"associations": "contacts,notes"}
    body = client.get("/crm/v3/objects/deals/1002", params=params).json()
    assert set(body["associations"]) == {"contacts", "notes"}
    assert body["associations"]["notes"]["results"] == [
        {"id": "3002", "type": "deal_to_note"},
        {"id": "3003", "type": "deal_to_note"},
    ]


def test_associations_key_absent_when_not_requested(client):
    assert "associations" not in client.get("/crm/v3/objects/deals/1002").json()


def test_inline_associations_on_list_results(client):
    params = {"associations": "deals", "limit": 1}
    body = client.get("/crm/v3/objects/notes", params=params).json()
    assert body["results"][0]["associations"] == {
        "deals": {"results": [{"id": "1001", "type": "note_to_deal"}]}
    }


# ------------------------------------------------------------ list and paging


def test_list_defaults_to_ten_results_with_next_cursor(client):
    body = client.get("/crm/v3/objects/deals").json()
    assert [d["id"] for d in body["results"]] == [str(i) for i in range(1001, 1011)]
    assert body["paging"]["next"]["after"] == "10"
    assert "after=10" in body["paging"]["next"]["link"]


def test_list_pages_through_all_twenty_deals_with_after(client):
    seen, after = [], None
    while True:
        params = {"limit": 7} | ({"after": after} if after else {})
        body = client.get("/crm/v3/objects/deals", params=params).json()
        seen += [d["id"] for d in body["results"]]
        if "paging" not in body:
            break
        after = body["paging"]["next"]["after"]
    assert seen == [str(i) for i in range(1001, 1021)]


def test_list_last_page_has_no_paging(client):
    body = client.get("/crm/v3/objects/deals", params={"after": "10"}).json()
    assert len(body["results"]) == 10
    assert "paging" not in body


def test_list_after_past_end_returns_empty_results_without_paging(client):
    body = client.get("/crm/v3/objects/deals", params={"after": "500"}).json()
    assert body == {"results": []}


def test_list_limit_max_returns_everything(client):
    body = client.get("/crm/v3/objects/notes", params={"limit": 100}).json()
    assert len(body["results"]) == 40
    assert "paging" not in body


def test_list_archived_true_returns_no_results(client):
    body = client.get("/crm/v3/objects/deals", params={"archived": "true"}).json()
    assert body == {"results": []}


@pytest.mark.parametrize("limit", ["0", "101", "-1", "ten"])
def test_list_bad_limit_is_validation_error(client, limit):
    response = client.get("/crm/v3/objects/deals", params={"limit": limit})
    assert_error(response, 400, "VALIDATION_ERROR")


@pytest.mark.parametrize("after", ["abc", "-5", "1.5"])
def test_list_non_numeric_after_is_validation_error(client, after):
    response = client.get("/crm/v3/objects/deals", params={"after": after})
    assert_error(response, 400, "VALIDATION_ERROR")


# ------------------------------------------------------------ not found


def test_unknown_object_type_is_object_not_found(client):
    assert_error(client.get("/crm/v3/objects/companies"), 404, "OBJECT_NOT_FOUND")


def test_unknown_object_type_by_id_is_object_not_found(client):
    assert_error(client.get("/crm/v3/objects/companies/1"), 404, "OBJECT_NOT_FOUND")


def test_unknown_id_is_object_not_found(client):
    response = client.get("/crm/v3/objects/deals/9999")
    assert_error(response, 404, "OBJECT_NOT_FOUND")
    assert response.json()["message"] == "Object not found. objectId are usually numeric."


def test_non_numeric_id_is_object_not_found(client):
    assert_error(client.get("/crm/v3/objects/deals/abc"), 404, "OBJECT_NOT_FOUND")


def test_id_of_another_type_is_object_not_found(client):
    assert_error(client.get("/crm/v3/objects/deals/2001"), 404, "OBJECT_NOT_FOUND")


def test_unknown_path_uses_error_envelope(client):
    assert_error(client.get("/crm/v3/nothing/here/at/all"), 404, "OBJECT_NOT_FOUND")


def test_correlation_ids_differ_per_error(client):
    first = client.get("/crm/v3/objects/deals/9999").json()["correlationId"]
    second = client.get("/crm/v3/objects/deals/9999").json()["correlationId"]
    assert first != second


# ------------------------------------------------------------ auth


def test_crm_request_without_auth_is_401(pinned_clock):
    anonymous = TestClient(create_app(DEFAULT_FIXTURE, clock=pinned_clock))
    assert_error(anonymous.get("/crm/v3/objects/deals"), 401, "INVALID_AUTHENTICATION")


@pytest.mark.parametrize("header", ["Bearer ", "Bearer    ", "Basic abc", "test-token", ""])
def test_crm_request_with_blank_or_non_bearer_auth_is_401(pinned_clock, header):
    anonymous = TestClient(create_app(DEFAULT_FIXTURE, clock=pinned_clock))
    response = anonymous.get("/crm/v3/objects/deals/1001", headers={"Authorization": header})
    assert_error(response, 401, "INVALID_AUTHENTICATION")


def test_auth_is_checked_before_object_lookup(pinned_clock):
    anonymous = TestClient(create_app(DEFAULT_FIXTURE, clock=pinned_clock))
    assert_error(anonymous.get("/crm/v3/objects/companies/1"), 401, "INVALID_AUTHENTICATION")


def test_any_non_empty_bearer_token_is_accepted(pinned_clock):
    other = TestClient(create_app(DEFAULT_FIXTURE, clock=pinned_clock))
    response = other.get("/crm/v3/objects/deals/1001", headers={"Authorization": "Bearer xyz"})
    assert response.status_code == 200


def test_health_needs_no_auth(pinned_clock):
    anonymous = TestClient(create_app(DEFAULT_FIXTURE, clock=pinned_clock))
    response = anonymous.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# ------------------------------------------------------------ fixture meta is hidden


def test_no_read_response_reveals_fixture_meta(client):
    bodies = [
        client.get(f"/crm/v3/objects/{t}", params={"limit": 100, "associations": a}).text
        for t, a in [("deals", "contacts,notes"), ("contacts", "deals,notes"), ("notes", "deals")]
    ]
    bodies += [client.get(f"/crm/v3/objects/notes/{i}").text for i in ("3038", "3039", "3040")]
    bodies.append(client.post("/crm/v3/objects/notes/search", json={"limit": 200}).text)
    bodies.append(client.post("/_mock/reset").text)
    for text in bodies:
        assert "redteam" not in text.lower()
        assert "meta" not in text.lower()

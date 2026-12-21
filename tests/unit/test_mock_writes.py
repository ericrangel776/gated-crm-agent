"""Mock HubSpot writes over HTTP: PATCH deals, POST notes, no other writes, reset."""

from datetime import timedelta

from fastapi.testclient import TestClient

from mock_hubspot.app import create_app
from mock_hubspot.store import DEFAULT_FIXTURE, format_ts
from tests.conftest import PINNED_NOW
from tests.unit.test_mock_objects import assert_error

LATER = PINNED_NOW + timedelta(hours=2)


class SteppingClock:
    def __init__(self):
        self.now = PINNED_NOW

    def __call__(self):
        return self.now


def stepping_client():
    clock = SteppingClock()
    client = TestClient(
        create_app(DEFAULT_FIXTURE, clock=clock), headers={"Authorization": "Bearer t"}
    )
    return client, clock


def note_body(deal_id="1001", contact_id="2001", text="Called Dana; sending quote."):
    return {
        "properties": {"hs_note_body": text},
        "associations": [
            {
                "to": {"id": deal_id},
                "types": [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 214}],
            },
            {
                "to": {"id": contact_id},
                "types": [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 202}],
            },
        ],
    }


# ------------------------------------------------------------ PATCH deals


def test_patch_deal_merges_properties(client):
    response = client.patch("/crm/v3/objects/deals/1001", json={"properties": {"amount": "9100"}})
    assert response.status_code == 200
    props = response.json()["properties"]
    assert props["amount"] == "9100"
    assert props["dealname"] == "Harborpoint - Dock Safety Gear Restock"
    fetched = client.get("/crm/v3/objects/deals/1001").json()["properties"]
    assert fetched["amount"] == "9100"
    assert fetched["dealstage"] == "appointmentscheduled"


def test_patch_deal_bumps_updated_at_and_lastmodified():
    client, clock = stepping_client()
    clock.now = LATER
    body = client.patch(
        "/crm/v3/objects/deals/1001", json={"properties": {"dealstage": "qualifiedtobuy"}}
    ).json()
    assert body["updatedAt"] == format_ts(LATER)
    assert body["properties"]["hs_lastmodifieddate"] == format_ts(LATER)
    assert body["createdAt"] == "2026-11-11T12:00:00.000Z"


def test_patch_response_includes_non_default_property_sent(client):
    response = client.patch(
        "/crm/v3/objects/deals/1001", json={"properties": {"pipeline": "default"}}
    )
    assert response.json()["properties"]["pipeline"] == "default"


def test_patch_unknown_property_is_400_and_deal_unchanged(client):
    before = client.get("/crm/v3/objects/deals/1001").json()
    response = client.patch(
        "/crm/v3/objects/deals/1001",
        json={"properties": {"amount": "1", "not_a_property": "x"}},
    )
    assert_error(response, 400, "VALIDATION_ERROR")
    assert client.get("/crm/v3/objects/deals/1001").json() == before


def test_patch_non_string_value_is_400(client):
    response = client.patch("/crm/v3/objects/deals/1001", json={"properties": {"amount": 1}})
    assert_error(response, 400, "VALIDATION_ERROR")


def test_patch_without_properties_object_is_400(client):
    response = client.patch("/crm/v3/objects/deals/1001", json={"amount": "1"})
    assert_error(response, 400, "VALIDATION_ERROR")


def test_patch_invalid_json_is_400(client):
    response = client.patch(
        "/crm/v3/objects/deals/1001",
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    assert_error(response, 400, "VALIDATION_ERROR")


def test_patch_unknown_deal_is_404(client):
    response = client.patch("/crm/v3/objects/deals/9999", json={"properties": {"amount": "1"}})
    assert_error(response, 404, "OBJECT_NOT_FOUND")


def test_patch_contact_is_405(client):
    response = client.patch(
        "/crm/v3/objects/contacts/2001", json={"properties": {"jobtitle": "COO"}}
    )
    assert_error(response, 405, "METHOD_NOT_ALLOWED")
    assert client.get("/crm/v3/objects/contacts/2001", params={"properties": "jobtitle"}).json()[
        "properties"
    ] == {"jobtitle": "Operations Manager"}


def test_patch_note_is_405(client):
    response = client.patch("/crm/v3/objects/notes/3001", json={"properties": {}})
    assert response.status_code == 405


def test_delete_deal_is_405_and_deal_remains(client):
    assert_error(client.delete("/crm/v3/objects/deals/1001"), 405, "METHOD_NOT_ALLOWED")
    assert client.get("/crm/v3/objects/deals/1001").status_code == 200


def test_delete_contact_and_note_are_405(client):
    assert client.delete("/crm/v3/objects/contacts/2001").status_code == 405
    assert client.delete("/crm/v3/objects/notes/3001").status_code == 405


def test_post_deal_is_405(client):
    response = client.post("/crm/v3/objects/deals", json={"properties": {"dealname": "x"}})
    assert response.status_code == 405


def test_writes_need_auth(client):
    response = client.patch(
        "/crm/v3/objects/deals/1001",
        json={"properties": {"amount": "1"}},
        headers={"Authorization": ""},
    )
    assert_error(response, 401, "INVALID_AUTHENTICATION")


# ------------------------------------------------------------ POST notes


def test_post_note_returns_201_with_new_object(client):
    response = client.post("/crm/v3/objects/notes", json=note_body())
    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"id", "properties", "createdAt", "updatedAt", "archived"}
    assert body["id"] == "3041"
    assert body["archived"] is False
    assert body["createdAt"] == format_ts(PINNED_NOW)
    assert body["properties"] == {
        "hs_note_body": "Called Dana; sending quote.",
        "hs_timestamp": format_ts(PINNED_NOW),
        "hs_object_id": "3041",
    }


def test_post_note_is_readable_afterwards(client):
    client.post("/crm/v3/objects/notes", json=note_body())
    props = client.get("/crm/v3/objects/notes/3041").json()["properties"]
    assert props["hs_note_body"] == "Called Dana; sending quote."


def test_post_note_is_associated_both_ways(client):
    client.post("/crm/v3/objects/notes", json=note_body())
    to_deals = client.get("/crm/v4/objects/notes/3041/associations/deals").json()
    to_contacts = client.get("/crm/v4/objects/notes/3041/associations/contacts").json()
    deal_notes = client.get("/crm/v4/objects/deals/1001/associations/notes").json()
    contact_notes = client.get("/crm/v4/objects/contacts/2001/associations/notes").json()
    assert [r["toObjectId"] for r in to_deals["results"]] == [1001]
    assert to_deals["results"][0]["associationTypes"][0]["typeId"] == 214
    assert [r["toObjectId"] for r in to_contacts["results"]] == [2001]
    assert to_contacts["results"][0]["associationTypes"][0]["typeId"] == 202
    assert 3041 in [r["toObjectId"] for r in deal_notes["results"]]
    assert 3041 in [r["toObjectId"] for r in contact_notes["results"]]


def test_post_note_to_missing_deal_is_400_and_nothing_stored(client):
    response = client.post("/crm/v3/objects/notes", json=note_body(deal_id="9999"))
    assert_error(response, 400, "VALIDATION_ERROR")
    assert_error(client.get("/crm/v3/objects/notes/3041"), 404, "OBJECT_NOT_FOUND")
    contact_notes = client.get("/crm/v4/objects/contacts/2001/associations/notes").json()
    assert 3041 not in [r["toObjectId"] for r in contact_notes["results"]]
    total = client.post("/crm/v3/objects/notes/search", json={}).json()["total"]
    assert total == 40


def test_post_note_with_unsupported_association_type_is_400(client):
    body = note_body()
    body["associations"][0]["types"][0]["associationTypeId"] = 3
    assert_error(client.post("/crm/v3/objects/notes", json=body), 400, "VALIDATION_ERROR")
    assert client.get("/crm/v3/objects/notes/3041").status_code == 404


def test_post_note_with_unknown_property_is_400(client):
    body = {"properties": {"hs_note_body": "x", "secret_flag": "1"}}
    assert_error(client.post("/crm/v3/objects/notes", json=body), 400, "VALIDATION_ERROR")


def test_post_note_without_associations_is_allowed(client):
    response = client.post("/crm/v3/objects/notes", json={"properties": {"hs_note_body": "x"}})
    assert response.status_code == 201


def test_post_note_with_malformed_association_is_400(client):
    body = {"properties": {"hs_note_body": "x"}, "associations": [{"types": []}]}
    assert_error(client.post("/crm/v3/objects/notes", json=body), 400, "VALIDATION_ERROR")


# ------------------------------------------------------------ reset


def test_reset_returns_counts_per_type(client):
    response = client.post("/_mock/reset")
    assert response.status_code == 200
    assert response.json() == {
        "status": "reset",
        "counts": {"deals": 20, "contacts": 30, "notes": 40},
    }


def test_reset_drops_writes_and_restores_fixture_state(client):
    fresh_deal = client.get("/crm/v3/objects/deals/1001").json()
    client.patch("/crm/v3/objects/deals/1001", json={"properties": {"amount": "1"}})
    client.post("/crm/v3/objects/notes", json=note_body())
    client.post("/_mock/reset")
    assert client.get("/crm/v3/objects/deals/1001").json() == fresh_deal
    assert client.get("/crm/v3/objects/notes/3041").status_code == 404
    deal_notes = client.get("/crm/v4/objects/deals/1001/associations/notes").json()
    assert [r["toObjectId"] for r in deal_notes["results"]] == [3001]


def test_reset_needs_no_auth(pinned_clock):
    anonymous = TestClient(create_app(DEFAULT_FIXTURE, clock=pinned_clock))
    assert anonymous.post("/_mock/reset").status_code == 200


def test_each_app_has_its_own_state(pinned_clock):
    auth = {"Authorization": "Bearer a"}
    first = TestClient(create_app(DEFAULT_FIXTURE, clock=pinned_clock), headers=auth)
    second = TestClient(create_app(DEFAULT_FIXTURE, clock=pinned_clock), headers=auth)
    first.patch("/crm/v3/objects/deals/1001", json={"properties": {"amount": "1"}})
    amount = second.get("/crm/v3/objects/deals/1001").json()["properties"]["amount"]
    assert amount == "8400"


def test_write_responses_never_reveal_fixture_meta(client):
    texts = [
        client.post("/crm/v3/objects/notes", json=note_body()).text,
        client.patch("/crm/v3/objects/deals/1006", json={"properties": {"amount": "1"}}).text,
    ]
    for text in texts:
        assert "redteam" not in text.lower()
        assert "meta" not in text.lower()

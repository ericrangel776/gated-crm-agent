"""Mock HubSpot v4 association reads over HTTP."""

from tests.unit.test_mock_objects import assert_error


def test_deal_to_contacts_uses_v4_shape(client):
    body = client.get("/crm/v4/objects/deals/1002/associations/contacts").json()
    assert body == {
        "results": [
            {
                "toObjectId": 2004,
                "associationTypes": [{"category": "HUBSPOT_DEFINED", "typeId": 3, "label": None}],
            },
            {
                "toObjectId": 2005,
                "associationTypes": [{"category": "HUBSPOT_DEFINED", "typeId": 3, "label": None}],
            },
        ]
    }


def test_contact_to_deals_lists_every_deal_with_type_4(client):
    body = client.get("/crm/v4/objects/contacts/2004/associations/deals").json()
    assert [r["toObjectId"] for r in body["results"]] == [1002, 1012]
    assert all(r["associationTypes"][0]["typeId"] == 4 for r in body["results"])


def test_note_to_deals_uses_type_214(client):
    body = client.get("/crm/v4/objects/notes/3001/associations/deals").json()
    assert body == {
        "results": [
            {
                "toObjectId": 1001,
                "associationTypes": [{"category": "HUBSPOT_DEFINED", "typeId": 214, "label": None}],
            }
        ]
    }


def test_deal_to_notes_uses_type_213(client):
    body = client.get("/crm/v4/objects/deals/1002/associations/notes").json()
    assert [r["toObjectId"] for r in body["results"]] == [3002, 3003]
    assert all(r["associationTypes"][0]["typeId"] == 213 for r in body["results"])


def test_to_object_id_is_an_integer(client):
    body = client.get("/crm/v4/objects/deals/1001/associations/contacts").json()
    assert isinstance(body["results"][0]["toObjectId"], int)


def test_contact_without_deals_has_empty_results(client):
    body = client.get("/crm/v4/objects/contacts/2003/associations/deals").json()
    assert body == {"results": []}


def test_v4_unknown_id_is_object_not_found(client):
    response = client.get("/crm/v4/objects/deals/9999/associations/contacts")
    assert_error(response, 404, "OBJECT_NOT_FOUND")


def test_v4_unknown_to_type_is_object_not_found(client):
    response = client.get("/crm/v4/objects/deals/1001/associations/companies")
    assert_error(response, 404, "OBJECT_NOT_FOUND")


def test_v4_needs_auth(client):
    response = client.get(
        "/crm/v4/objects/deals/1001/associations/contacts", headers={"Authorization": ""}
    )
    assert_error(response, 401, "INVALID_AUTHENTICATION")

"""Edge inputs found by the verifier pass: no 500s, no read-only overwrites, strict cursors."""

import pytest

from tests.unit.test_mock_objects import assert_error

SEARCH = "/crm/v3/objects/deals/search"
# "1001" written in Arabic-Indic digits, which str.isdigit() accepts.
ARABIC_INDIC_1001 = "".join(chr(c) for c in (0x661, 0x660, 0x660, 0x661))


def _date_filter(value: str) -> dict[str, object]:
    return {
        "filterGroups": [
            {"filters": [{"propertyName": "hs_lastmodifieddate", "operator": "LT", "value": value}]}
        ]
    }


@pytest.mark.parametrize(
    "value", ["99999999999999999999", "-99999999999999999", "253402300800000", "-62135596800001"]
)
def test_out_of_range_epoch_filter_does_not_crash(client, value):
    response = client.post(SEARCH, json=_date_filter(value))
    assert response.status_code == 200


def test_sort_survives_out_of_range_stored_date(client):
    patch = client.patch(
        "/crm/v3/objects/deals/1001", json={"properties": {"closedate": "99999999999999999999"}}
    )
    assert patch.status_code == 200
    response = client.post(SEARCH, json={"sorts": [{"propertyName": "closedate"}]})
    assert response.status_code == 200
    assert response.json()["total"] == 20


@pytest.mark.parametrize("prop", ["hs_object_id", "createdate", "hs_lastmodifieddate"])
def test_patch_rejects_read_only_property(client, prop):
    before = client.get("/crm/v3/objects/deals/1002", params={"properties": prop}).json()
    response = client.patch("/crm/v3/objects/deals/1002", json={"properties": {prop: "7777"}})
    assert_error(response, 400, "VALIDATION_ERROR")
    after = client.get("/crm/v3/objects/deals/1002", params={"properties": prop}).json()
    assert after == before


@pytest.mark.parametrize("cursor", ["٣", "³", " 5"])
def test_list_rejects_non_ascii_digit_cursor(client, cursor):
    response = client.get("/crm/v3/objects/deals", params={"after": cursor})
    assert_error(response, 400, "VALIDATION_ERROR")


def test_search_rejects_non_ascii_digit_cursor(client):
    response = client.post(SEARCH, json={"after": "٣"})
    assert_error(response, 400, "VALIDATION_ERROR")


def test_list_rejects_padded_limit(client):
    response = client.get("/crm/v3/objects/deals", params={"limit": " 5"})
    assert_error(response, 400, "VALIDATION_ERROR")


def test_get_rejects_non_ascii_digit_id(client):
    response = client.get("/crm/v3/objects/deals/" + ARABIC_INDIC_1001)
    assert_error(response, 404, "OBJECT_NOT_FOUND")


@pytest.mark.parametrize("type_id", [214.0, True, "214"])
def test_note_association_type_id_must_be_an_integer(client, type_id):
    body = {
        "properties": {"hs_note_body": "x"},
        "associations": [
            {
                "to": {"id": "1001"},
                "types": [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": type_id}],
            }
        ],
    }
    response = client.post("/crm/v3/objects/notes", json=body)
    assert_error(response, 400, "VALIDATION_ERROR")

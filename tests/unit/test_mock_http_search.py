"""Mock HubSpot search over HTTP: body handling, paging, shapes, validation errors."""

from datetime import timedelta

import pytest

from mock_hubspot.store import format_ts
from tests.conftest import PINNED_NOW
from tests.unit.test_mock_objects import assert_error

SEARCH = "/crm/v3/objects/deals/search"
STALE_DEAL_IDS = ["1002", "1003", "1005", "1008", "1010", "1013"]


def stale_query(**extra):
    cutoff = format_ts(PINNED_NOW - timedelta(days=30))
    return {
        "filterGroups": [
            {
                "filters": [
                    {
                        "propertyName": "dealstage",
                        "operator": "NOT_IN",
                        "values": ["closedwon", "closedlost"],
                    },
                    {"propertyName": "hs_lastmodifieddate", "operator": "LT", "value": cutoff},
                ]
            }
        ],
        **extra,
    }


def test_stale_deal_query_returns_exactly_the_six_stale_deals(client):
    body = client.post(SEARCH, json=stale_query()).json()
    assert body["total"] == 6
    assert [d["id"] for d in body["results"]] == STALE_DEAL_IDS
    assert "paging" not in body


def test_stale_deal_query_accepts_epoch_millis_cutoff(client):
    cutoff_ms = int((PINNED_NOW - timedelta(days=30)).timestamp() * 1000)
    query = stale_query()
    query["filterGroups"][0]["filters"][1]["value"] = str(cutoff_ms)
    body = client.post(SEARCH, json=query).json()
    assert [d["id"] for d in body["results"]] == STALE_DEAL_IDS


def test_search_results_use_object_shape_with_default_properties(client):
    result = client.post(SEARCH, json=stale_query(limit=1)).json()["results"][0]
    assert set(result) == {"id", "properties", "createdAt", "updatedAt", "archived"}
    assert result["archived"] is False
    assert set(result["properties"]) == {
        "dealname",
        "amount",
        "dealstage",
        "closedate",
        "pipeline",
        "createdate",
        "hs_lastmodifieddate",
        "hs_object_id",
    }


def test_search_properties_selects_returned_properties(client):
    body = client.post(SEARCH, json=stale_query(properties=["dealname", "nope"])).json()
    assert all(set(d["properties"]) == {"dealname"} for d in body["results"])


def test_search_limit_pages_with_after_and_keeps_total(client):
    first = client.post(SEARCH, json=stale_query(limit=4)).json()
    assert first["total"] == 6
    assert [d["id"] for d in first["results"]] == STALE_DEAL_IDS[:4]
    assert first["paging"] == {"next": {"after": "4"}}
    second = client.post(SEARCH, json=stale_query(limit=4, after="4")).json()
    assert second["total"] == 6
    assert [d["id"] for d in second["results"]] == STALE_DEAL_IDS[4:]
    assert "paging" not in second


def test_search_default_limit_is_ten(client):
    body = client.post(SEARCH, json={}).json()
    assert body["total"] == 20
    assert len(body["results"]) == 10
    assert body["paging"] == {"next": {"after": "10"}}


def test_search_limit_200_is_allowed(client):
    body = client.post("/crm/v3/objects/notes/search", json={"limit": 200}).json()
    assert body["total"] == 40
    assert len(body["results"]) == 40


def test_search_after_past_end_is_empty_without_paging(client):
    body = client.post(SEARCH, json={"after": "100"}).json()
    assert body == {"total": 20, "results": []}


def test_search_with_no_body_matches_everything(client):
    assert client.post(SEARCH).json()["total"] == 20


def test_search_query_matches_text(client):
    body = client.post("/crm/v3/objects/contacts/search", json={"query": "dana"}).json()
    assert "2001" in [c["id"] for c in body["results"]]


def test_search_sort_descending_by_amount(client):
    body = client.post(
        SEARCH,
        json={"sorts": [{"propertyName": "amount", "direction": "DESCENDING"}], "limit": 200},
    ).json()
    amounts = [float(d["properties"]["amount"]) for d in body["results"]]
    assert amounts == sorted(amounts, reverse=True)


@pytest.mark.parametrize("limit", [0, 201, -1, "lots", True])
def test_search_bad_limit_is_validation_error(client, limit):
    assert_error(client.post(SEARCH, json={"limit": limit}), 400, "VALIDATION_ERROR")


@pytest.mark.parametrize("after", ["abc", "-1", 1.5])
def test_search_bad_after_is_validation_error(client, after):
    assert_error(client.post(SEARCH, json={"after": after}), 400, "VALIDATION_ERROR")


def test_search_unknown_property_filter_is_validation_error(client):
    bad = {"propertyName": "nope", "operator": "EQ", "value": "1"}
    body = {"filterGroups": [{"filters": [bad]}]}
    response = client.post(SEARCH, json=body)
    assert_error(response, 400, "VALIDATION_ERROR")
    assert "nope" in response.json()["message"]


def test_search_too_many_filter_groups_is_validation_error(client):
    group = {"filters": [{"propertyName": "amount", "operator": "HAS_PROPERTY"}]}
    response = client.post(SEARCH, json={"filterGroups": [group] * 6})
    assert_error(response, 400, "VALIDATION_ERROR")


def test_search_non_object_body_is_validation_error(client):
    assert_error(client.post(SEARCH, json=["x"]), 400, "VALIDATION_ERROR")


def test_search_bad_properties_is_validation_error(client):
    assert_error(client.post(SEARCH, json={"properties": "dealname"}), 400, "VALIDATION_ERROR")


def test_search_unknown_type_is_object_not_found(client):
    response = client.post("/crm/v3/objects/companies/search", json={})
    assert_error(response, 404, "OBJECT_NOT_FOUND")


def test_search_needs_auth(client):
    response = client.post(SEARCH, json={}, headers={"Authorization": ""})
    assert_error(response, 401, "INVALID_AUTHENTICATION")


def test_search_sees_writes(client):
    client.patch("/crm/v3/objects/deals/1002", json={"properties": {"dealname": "x"}})
    ids = [d["id"] for d in client.post(SEARCH, json=stale_query()).json()["results"]]
    assert "1002" not in ids

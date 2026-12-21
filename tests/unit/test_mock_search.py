"""Unit tests for the pure HubSpot search semantics in mock_hubspot/search.py."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest

from mock_hubspot.search import (
    MAX_FILTER_GROUPS,
    MAX_FILTERS_PER_GROUP,
    MAX_FILTERS_TOTAL,
    SearchValidationError,
    search,
)
from mock_hubspot.store import CrmObject, ObjectType

T0 = datetime(2026, 1, 1, tzinfo=UTC)

DEAL_PROPS = {
    "dealname",
    "amount",
    "dealstage",
    "pipeline",
    "closedate",
    "createdate",
    "hs_lastmodifieddate",
    "hs_object_id",
}


def deal(id_: str, **props: str) -> CrmObject:
    return CrmObject(
        id=id_,
        type="deals",
        properties={"hs_object_id": id_, **props},
        created_at=T0,
        updated_at=T0,
    )


def contact(id_: str, **props: str) -> CrmObject:
    return CrmObject(
        id=id_,
        type="contacts",
        properties={"hs_object_id": id_, **props},
        created_at=T0,
        updated_at=T0,
    )


DEALS = [
    deal(
        "1003",
        dealname="Harbor Point Widgets",
        amount="18000",
        dealstage="contractsent",
        hs_lastmodifieddate="2026-01-10T00:00:00Z",
    ),
    deal(
        "1001",
        dealname="Ridge Fasteners Renewal",
        amount="9000",
        dealstage="closedwon",
        hs_lastmodifieddate="2025-11-01T00:00:00Z",
    ),
    deal(
        "1002",
        dealname="Pallet Racking",
        amount="250",
        dealstage="qualifiedtobuy",
        hs_lastmodifieddate="2025-10-15T12:00:00Z",
    ),
    deal("1010", dealname="No Amount Deal", dealstage="closedlost"),
]


def run(
    body: dict[str, Any],
    objects: Sequence[CrmObject] = DEALS,
    object_type: ObjectType = "deals",
    known: set[str] = DEAL_PROPS,
) -> list[str]:
    return [o.id for o in search(object_type, objects, body, known)]


def flt(prop: str, op: str, **kw: Any) -> dict[str, Any]:
    return {"propertyName": prop, "operator": op, **kw}


def one(*filters: dict[str, Any]) -> dict[str, Any]:
    return {"filterGroups": [{"filters": list(filters)}]}


# --- empty inputs and default order


def test_missing_filter_groups_returns_all_sorted_by_numeric_id():
    assert run({}) == ["1001", "1002", "1003", "1010"]


def test_empty_filter_groups_list_matches_all():
    assert run({"filterGroups": []}) == ["1001", "1002", "1003", "1010"]


def test_empty_objects_returns_empty_list():
    assert run(one(flt("amount", "GT", value="1")), objects=[]) == []


def test_default_order_is_numeric_not_lexicographic():
    objs = [deal("10"), deal("9"), deal("100")]
    assert run({}, objects=objs) == ["9", "10", "100"]


def test_paging_and_properties_keys_are_ignored():
    body = {"properties": ["dealname"], "limit": 1, "after": "2"}
    assert run(body) == ["1001", "1002", "1003", "1010"]


# --- operators


def test_eq_is_case_insensitive():
    assert run(one(flt("dealstage", "EQ", value="CLOSEDWON"))) == ["1001"]


def test_eq_compares_numbers_numerically():
    assert run(one(flt("amount", "EQ", value="18000.0"))) == ["1003"]


def test_neq_excludes_match_and_includes_missing_property():
    assert run(one(flt("amount", "NEQ", value="9000"))) == ["1002", "1003", "1010"]


def test_lt_compares_numerically():
    assert run(one(flt("amount", "LT", value="9000"))) == ["1002"]


def test_lte_includes_equal_value():
    assert run(one(flt("amount", "LTE", value="9000"))) == ["1001", "1002"]


def test_gt_compares_numerically_not_as_strings():
    # As strings "250" > "18000"; numerically it is not.
    assert run(one(flt("amount", "GT", value="1000"))) == ["1001", "1003"]


def test_gte_includes_equal_value():
    assert run(one(flt("amount", "GTE", value="18000"))) == ["1003"]


def test_numeric_filter_value_may_be_a_json_number():
    assert run(one(flt("amount", "GT", value=1000))) == ["1001", "1003"]


def test_between_is_inclusive_at_both_ends():
    assert run(one(flt("amount", "BETWEEN", value="250", highValue="9000"))) == ["1001", "1002"]


def test_in_matches_any_listed_value_case_insensitively():
    assert run(one(flt("dealstage", "IN", values=["ClosedWon", "contractsent"]))) == [
        "1001",
        "1003",
    ]


def test_not_in_excludes_listed_values():
    assert run(one(flt("dealstage", "NOT_IN", values=["closedwon", "closedlost"]))) == [
        "1002",
        "1003",
    ]


def test_has_property_matches_only_objects_with_the_property():
    assert run(one(flt("amount", "HAS_PROPERTY"))) == ["1001", "1002", "1003"]


def test_not_has_property_matches_only_objects_without_the_property():
    assert run(one(flt("amount", "NOT_HAS_PROPERTY"))) == ["1010"]


def test_contains_token_matches_whole_token_case_insensitively():
    assert run(one(flt("dealname", "CONTAINS_TOKEN", value="widgets"))) == ["1003"]


def test_contains_token_does_not_match_partial_token_without_wildcard():
    assert run(one(flt("dealname", "CONTAINS_TOKEN", value="widget"))) == []


def test_contains_token_supports_wildcards():
    assert run(one(flt("dealname", "CONTAINS_TOKEN", value="*asten*"))) == ["1001"]


def test_not_contains_token_excludes_matches_and_keeps_missing():
    objs = [*DEALS, deal("1020")]
    result = run(one(flt("dealname", "NOT_CONTAINS_TOKEN", value="deal")), objects=objs)
    assert result == ["1001", "1002", "1003", "1020"]


# --- missing property


@pytest.mark.parametrize("op", ["EQ", "LT", "LTE", "GT", "GTE", "CONTAINS_TOKEN"])
def test_missing_property_never_matches_comparison_operators(op):
    assert "1010" not in run(one(flt("amount", op, value="0")))


def test_missing_property_never_matches_between():
    result = run(one(flt("amount", "BETWEEN", value="-1", highValue="1e9")))
    assert result == ["1001", "1002", "1003"]


def test_missing_property_never_matches_in():
    assert "1010" not in run(one(flt("amount", "IN", values=["0", "250"])))


# --- dates


def test_date_filter_accepts_iso_8601_value():
    result = run(one(flt("hs_lastmodifieddate", "LT", value="2025-12-01T00:00:00Z")))
    assert result == ["1001", "1002"]


def test_date_filter_accepts_epoch_millis_value():
    cutoff_ms = str(int(datetime(2025, 12, 1, tzinfo=UTC).timestamp() * 1000))
    result = run(one(flt("hs_lastmodifieddate", "LT", value=cutoff_ms)))
    assert result == ["1001", "1002"]


def test_date_compare_handles_offsets_as_instants():
    # 2025-10-15T12:00Z == 2025-10-15T07:00-05:00
    result = run(one(flt("hs_lastmodifieddate", "EQ", value="2025-10-15T07:00:00-05:00")))
    assert result == ["1002"]


def test_stored_epoch_millis_date_compares_with_iso_filter():
    ms = str(int(datetime(2025, 6, 1, tzinfo=UTC).timestamp() * 1000))
    objs = [deal("1", hs_lastmodifieddate=ms), deal("2", hs_lastmodifieddate="2026-06-01")]
    assert run(one(flt("hs_lastmodifieddate", "LT", value="2026-01-01")), objects=objs) == ["1"]


def test_stale_deal_query_shape():
    body = one(
        flt("dealstage", "NOT_IN", values=["closedwon", "closedlost"]),
        flt("hs_lastmodifieddate", "LT", value="2025-12-01T00:00:00Z"),
    )
    assert run(body) == ["1002"]


# --- AND / OR


def test_filters_within_group_are_anded():
    body = one(flt("amount", "GT", value="1000"), flt("dealstage", "EQ", value="closedwon"))
    assert run(body) == ["1001"]


def test_filter_groups_are_ored():
    body = {
        "filterGroups": [
            {"filters": [flt("dealstage", "EQ", value="closedwon")]},
            {"filters": [flt("amount", "LT", value="1000")]},
        ]
    }
    assert run(body) == ["1001", "1002"]


# --- query


def test_query_matches_token_prefix_case_insensitively():
    assert run({"query": "harb"}) == ["1003"]


def test_query_requires_every_query_token():
    assert run({"query": "pallet racking"}) == ["1002"]
    assert run({"query": "pallet widgets"}) == []


def test_query_only_searches_the_types_searchable_properties():
    # "contractsent" is a dealstage, not part of dealname.
    assert run({"query": "contractsent"}) == []


def test_query_is_anded_with_filters():
    body = {**one(flt("amount", "GT", value="1000")), "query": "r"}
    assert run(body) == ["1001"]


def test_query_over_contacts_matches_email_tokens():
    objs = [
        contact("2001", firstname="Dana", email="dana.ortiz@harborpoint.example"),
        contact("2002", firstname="Lee", email="lee@ridgeline.example"),
    ]
    result = run({"query": "harborpoint"}, objects=objs, object_type="contacts", known=set())
    assert result == ["2001"]


def test_empty_query_string_matches_all():
    assert run({"query": ""}) == ["1001", "1002", "1003", "1010"]


# --- sorting


def test_sort_ascending_is_numeric_and_missing_goes_last():
    body = {"sorts": [{"propertyName": "amount", "direction": "ASCENDING"}]}
    assert run(body) == ["1002", "1001", "1003", "1010"]


def test_sort_descending_keeps_missing_last():
    body = {"sorts": [{"propertyName": "amount", "direction": "DESCENDING"}]}
    assert run(body) == ["1003", "1001", "1002", "1010"]


def test_sort_accepts_bare_property_name_as_ascending():
    assert run({"sorts": ["amount"]}) == ["1002", "1001", "1003", "1010"]


def test_sort_on_date_orders_by_instant():
    body = {"sorts": [{"propertyName": "hs_lastmodifieddate", "direction": "DESCENDING"}]}
    assert run(body) == ["1003", "1001", "1002", "1010"]


def test_sort_ties_keep_ascending_id_order():
    objs = [deal("3", amount="5"), deal("1", amount="5"), deal("2", amount="1")]
    body = {"sorts": [{"propertyName": "amount", "direction": "DESCENDING"}]}
    assert run(body, objects=objs) == ["1", "3", "2"]


def test_empty_sorts_list_uses_default_order():
    assert run({"sorts": []}) == ["1001", "1002", "1003", "1010"]


# --- validation


def _groups(n: int, filters_each: int = 1) -> dict[str, Any]:
    return {
        "filterGroups": [
            {"filters": [flt("amount", "HAS_PROPERTY")] * filters_each} for _ in range(n)
        ]
    }


def test_max_filter_groups_is_allowed():
    assert run(_groups(MAX_FILTER_GROUPS)) == ["1001", "1002", "1003"]


def test_too_many_filter_groups_raises():
    with pytest.raises(SearchValidationError, match="filterGroups"):
        run(_groups(MAX_FILTER_GROUPS + 1))


def test_too_many_filters_in_one_group_raises():
    with pytest.raises(SearchValidationError, match="too many filters"):
        run(_groups(1, MAX_FILTERS_PER_GROUP + 1))


def test_too_many_filters_in_total_raises():
    groups_needed = MAX_FILTERS_TOTAL // MAX_FILTERS_PER_GROUP + 1
    assert groups_needed <= MAX_FILTER_GROUPS
    with pytest.raises(SearchValidationError, match="in total"):
        run(_groups(groups_needed, MAX_FILTERS_PER_GROUP))


def test_more_than_one_sort_raises():
    with pytest.raises(SearchValidationError, match="one sort"):
        run({"sorts": ["amount", "dealname"]})


def test_unknown_operator_raises():
    with pytest.raises(SearchValidationError, match="operator"):
        run(one(flt("amount", "LIKE", value="1")))


@pytest.mark.parametrize("op", ["EQ", "NEQ", "LT", "LTE", "GT", "GTE", "CONTAINS_TOKEN"])
def test_single_value_operator_without_value_raises(op):
    with pytest.raises(SearchValidationError, match="needs a value"):
        run(one(flt("amount", op)))


def test_between_without_high_value_raises():
    with pytest.raises(SearchValidationError, match="highValue"):
        run(one(flt("amount", "BETWEEN", value="1")))


@pytest.mark.parametrize("values", [None, [], "closedwon"])
def test_in_without_values_list_raises(values):
    with pytest.raises(SearchValidationError, match="values"):
        run(one(flt("dealstage", "IN", values=values)))


def test_filter_on_unknown_property_raises():
    with pytest.raises(SearchValidationError, match="unknown property"):
        run(one(flt("not_a_prop", "HAS_PROPERTY")))


def test_sort_on_unknown_property_raises():
    with pytest.raises(SearchValidationError, match="unknown property"):
        run({"sorts": [{"propertyName": "not_a_prop", "direction": "ASCENDING"}]})


def test_unknown_sort_direction_raises():
    with pytest.raises(SearchValidationError, match="direction"):
        run({"sorts": [{"propertyName": "amount", "direction": "UP"}]})


@pytest.mark.parametrize(
    "body",
    [
        {"filterGroups": {"filters": []}},
        {"filterGroups": ["oops"]},
        {"filterGroups": [{"filters": "oops"}]},
        {"filterGroups": [{"filters": ["oops"]}]},
        {"filterGroups": [{"filters": [{"operator": "HAS_PROPERTY"}]}]},
        {"sorts": "amount"},
        {"sorts": [42]},
        {"query": 42},
    ],
)
def test_malformed_shapes_raise(body):
    with pytest.raises(SearchValidationError):
        run(body)

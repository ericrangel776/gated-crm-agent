"""HubSpot CRM search semantics: filterGroups, sorts, query.

CONTRACT: search() is pure. It receives objects from CrmStore and the parsed JSON body of
POST /crm/v3/objects/{type}/search, and returns the matching objects in order (before
paging). Paging, `properties` selection and response shaping happen in app.py.
"""

from __future__ import annotations

import functools
import math
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from mock_hubspot.store import CrmObject, ObjectType

MAX_FILTER_GROUPS = 5
MAX_FILTERS_PER_GROUP = 6
MAX_FILTERS_TOTAL = 18

# Properties the free-text `query` matches against, per type.
SEARCHABLE_PROPERTIES: dict[ObjectType, tuple[str, ...]] = {
    "deals": ("dealname",),
    "contacts": ("firstname", "lastname", "email", "company", "phone"),
    "notes": ("hs_note_body",),
}


class SearchValidationError(ValueError):
    """The search body breaks HubSpot's rules; app.py turns it into 400 VALIDATION_ERROR."""


def search(
    object_type: ObjectType,
    objects: Sequence[CrmObject],
    body: dict[str, Any],
    known_properties: set[str],
) -> list[CrmObject]:
    """Filter and sort `objects` per `body`. `known_properties` is every property name that
    exists on this type; filtering or sorting on any other name raises SearchValidationError."""
    if not isinstance(body, dict):
        raise SearchValidationError("request body must be a JSON object")
    groups = _parse_filter_groups(body.get("filterGroups"), known_properties)
    sort = _parse_sorts(body.get("sorts"), known_properties)
    query_tokens = _parse_query(body.get("query"))
    searchable = SEARCHABLE_PROPERTIES[object_type]

    matched = [
        obj
        for obj in objects
        if (not groups or any(all(f.matches(obj) for f in group) for group in groups))
        and _matches_query(obj, query_tokens, searchable)
    ]
    return _sort(matched, sort)


# ---------------------------------------------------------------- filters

_NO_VALUE_OPERATORS = frozenset({"HAS_PROPERTY", "NOT_HAS_PROPERTY"})
_SINGLE_VALUE_OPERATORS = frozenset(
    {"EQ", "NEQ", "LT", "LTE", "GT", "GTE", "CONTAINS_TOKEN", "NOT_CONTAINS_TOKEN"}
)
_LIST_OPERATORS = frozenset({"IN", "NOT_IN"})
_OPERATORS = _NO_VALUE_OPERATORS | _SINGLE_VALUE_OPERATORS | _LIST_OPERATORS | {"BETWEEN"}
# Operators that match an object lacking the property.
_MATCH_MISSING = frozenset({"NOT_HAS_PROPERTY", "NEQ", "NOT_IN", "NOT_CONTAINS_TOKEN"})

DATE_PROPERTIES = frozenset(
    {
        "createdate",
        "hs_lastmodifieddate",
        "lastmodifieddate",
        "closedate",
        "hs_timestamp",
        "hs_createdate",
    }
)


@dataclass(frozen=True)
class _Filter:
    property_name: str
    operator: str
    value: str | None = None
    high_value: str | None = None
    values: tuple[str, ...] = ()

    def matches(self, obj: CrmObject) -> bool:
        actual = obj.properties.get(self.property_name)
        if actual is None:
            return self.operator in _MATCH_MISSING
        op, prop = self.operator, self.property_name
        if op == "HAS_PROPERTY":
            return True
        if op == "NOT_HAS_PROPERTY":
            return False
        if op in _LIST_OPERATORS:
            found = any(_compare(prop, actual, v) == 0 for v in self.values)
            return found if op == "IN" else not found
        if op == "BETWEEN":
            assert self.value is not None and self.high_value is not None
            return (
                _compare(prop, actual, self.value) >= 0 >= _compare(prop, actual, self.high_value)
            )
        assert self.value is not None
        if op in ("CONTAINS_TOKEN", "NOT_CONTAINS_TOKEN"):
            found = _contains_tokens(actual, self.value)
            return found if op == "CONTAINS_TOKEN" else not found
        cmp = _compare(prop, actual, self.value)
        return {
            "EQ": cmp == 0,
            "NEQ": cmp != 0,
            "LT": cmp < 0,
            "LTE": cmp <= 0,
            "GT": cmp > 0,
            "GTE": cmp >= 0,
        }[op]


def _parse_filter_groups(raw: Any, known: set[str]) -> list[list[_Filter]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise SearchValidationError("filterGroups must be a list")
    if len(raw) > MAX_FILTER_GROUPS:
        raise SearchValidationError(f"too many filterGroups: {len(raw)} (max {MAX_FILTER_GROUPS})")
    groups: list[list[_Filter]] = []
    total = 0
    for i, group in enumerate(raw):
        if not isinstance(group, dict) or not isinstance(group.get("filters", []), list):
            raise SearchValidationError(f"filterGroups[{i}] must be an object with a filters list")
        filters = group.get("filters", [])
        if len(filters) > MAX_FILTERS_PER_GROUP:
            raise SearchValidationError(
                f"too many filters in filterGroups[{i}]: {len(filters)} "
                f"(max {MAX_FILTERS_PER_GROUP})"
            )
        total += len(filters)
        if total > MAX_FILTERS_TOTAL:
            raise SearchValidationError(f"too many filters in total (max {MAX_FILTERS_TOTAL})")
        groups.append(
            [
                _parse_filter(f, f"filterGroups[{i}].filters[{j}]", known)
                for j, f in enumerate(filters)
            ]
        )
    return groups


def _parse_filter(raw: Any, where: str, known: set[str]) -> _Filter:
    if not isinstance(raw, dict):
        raise SearchValidationError(f"{where} must be an object")
    prop = raw.get("propertyName")
    if not isinstance(prop, str) or not prop:
        raise SearchValidationError(f"{where}: propertyName is required")
    if prop not in known:
        raise SearchValidationError(f"{where}: unknown property {prop!r}")
    op = raw.get("operator")
    if op not in _OPERATORS:
        raise SearchValidationError(f"{where}: unknown operator {op!r}")
    if op in _NO_VALUE_OPERATORS:
        return _Filter(prop, op)
    if op in _LIST_OPERATORS:
        values = raw.get("values")
        if not isinstance(values, list) or not values:
            raise SearchValidationError(f"{where}: operator {op} needs a non-empty values list")
        return _Filter(prop, op, values=tuple(_scalar(v, where) for v in values))
    value = _scalar(raw.get("value"), where, f"operator {op} needs a value")
    if op == "BETWEEN":
        high = _scalar(raw.get("highValue"), where, "operator BETWEEN needs a highValue")
        return _Filter(prop, op, value=value, high_value=high)
    return _Filter(prop, op, value=value)


def _scalar(value: Any, where: str, missing_msg: str = "values must be scalars") -> str:
    if value is None:
        raise SearchValidationError(f"{where}: {missing_msg}")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str | int | float):
        return str(value)
    raise SearchValidationError(f"{where}: {missing_msg}")


# ---------------------------------------------------------------- comparison


def _parse_number(value: str) -> float | None:
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _parse_instant(value: str) -> datetime | None:
    text = value.strip()
    digits = text.removeprefix("-")
    if digits.isascii() and digits.isdigit():
        try:
            return datetime.fromtimestamp(int(text) / 1000, UTC)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _sign(a: Any, b: Any) -> int:
    return int(a > b) - int(a < b)


def _compare(prop: str, left: str, right: str) -> int:
    """Three-way compare: dates as instants, numbers numerically, else case-insensitive text."""
    if prop in DATE_PROPERTIES:
        left_at, right_at = _parse_instant(left), _parse_instant(right)
        if left_at is not None and right_at is not None:
            return _sign(left_at, right_at)
    left_num, right_num = _parse_number(left), _parse_number(right)
    if left_num is not None and right_num is not None:
        return _sign(left_num, right_num)
    return _sign(left.casefold(), right.casefold())


# ---------------------------------------------------------------- tokens and query

_TOKEN = re.compile(r"\w+")
_PATTERN_TOKEN = re.compile(r"[\w*]+")


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.casefold())


def _contains_tokens(actual: str, pattern: str) -> bool:
    """Every token of `pattern` (with * as wildcard) matches some token of `actual`."""
    tokens = _tokens(actual)
    wanted = _PATTERN_TOKEN.findall(pattern.casefold())
    if not wanted:
        return False
    for piece in wanted:
        regex = re.compile(".*".join(re.escape(part) for part in piece.split("*")))
        if not any(regex.fullmatch(token) for token in tokens):
            return False
    return True


def _parse_query(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, str):
        raise SearchValidationError("query must be a string")
    return _tokens(raw)


def _matches_query(obj: CrmObject, query_tokens: list[str], searchable: tuple[str, ...]) -> bool:
    if not query_tokens:
        return True
    tokens = [t for name in searchable for t in _tokens(obj.properties.get(name, ""))]
    return all(any(t.startswith(q) for t in tokens) for q in query_tokens)


# ---------------------------------------------------------------- sorting


@dataclass(frozen=True)
class _Sort:
    property_name: str
    descending: bool


def _parse_sorts(raw: Any, known: set[str]) -> _Sort | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise SearchValidationError("sorts must be a list")
    if len(raw) > 1:
        raise SearchValidationError(f"at most one sort is allowed, got {len(raw)}")
    if not raw:
        return None
    item = raw[0]
    prop: Any
    direction: Any
    if isinstance(item, str):
        prop, direction = item, "ASCENDING"
    elif isinstance(item, dict):
        prop, direction = item.get("propertyName"), item.get("direction", "ASCENDING")
    else:
        raise SearchValidationError("sorts[0] must be a property name or an object")
    if not isinstance(prop, str) or not prop:
        raise SearchValidationError("sorts[0]: propertyName is required")
    if prop not in known:
        raise SearchValidationError(f"sorts[0]: unknown property {prop!r}")
    if direction not in ("ASCENDING", "DESCENDING"):
        raise SearchValidationError(f"sorts[0]: unknown direction {direction!r}")
    return _Sort(prop, direction == "DESCENDING")


def _id_key(obj: CrmObject) -> tuple[int, str]:
    return (int(obj.id), obj.id) if obj.id.isdigit() else (sys.maxsize, obj.id)


def _sort(objects: list[CrmObject], sort: _Sort | None) -> list[CrmObject]:
    by_id = sorted(objects, key=_id_key)
    if sort is None:
        return by_id
    prop = sort.property_name
    present = [o for o in by_id if prop in o.properties]
    missing = [o for o in by_id if prop not in o.properties]

    def cmp(a: CrmObject, b: CrmObject) -> int:
        return _compare(prop, a.properties[prop], b.properties[prop])

    # sorted() is stable, so ties keep ascending-id order in both directions.
    ordered = sorted(present, key=functools.cmp_to_key(cmp), reverse=sort.descending)
    return ordered + missing

"""In-memory CRM state for the mock, loaded from a fixture file.

CONTRACT (shared by app.py, search.py and tests; change only together):
- Object types are "deals", "contacts", "notes".
- Ids are numeric strings, unique per type.
- All property values are strings, as in HubSpot.
- Associations are stored per object as {to_type: [ids]} and kept symmetric.
- Timestamps are timezone-aware UTC datetimes produced from the injected clock.
"""

from __future__ import annotations

import builtins
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

ObjectType = Literal["deals", "contacts", "notes"]
OBJECT_TYPES: tuple[ObjectType, ...] = ("deals", "contacts", "notes")

Clock = Callable[[], datetime]

DEFAULT_FIXTURE = Path(__file__).parent / "fixtures" / "ridgeline.json"

# HubSpot-defined association type ids, keyed by (from_type, to_type).
ASSOCIATION_TYPE_IDS: dict[tuple[str, str], int] = {
    ("deals", "contacts"): 3,
    ("contacts", "deals"): 4,
    ("notes", "contacts"): 202,
    ("contacts", "notes"): 201,
    ("notes", "deals"): 214,
    ("deals", "notes"): 213,
}


def utc_now() -> datetime:
    """Real clock used outside tests."""
    return datetime.now(UTC)


class UnknownObjectError(KeyError):
    """The object type or id does not exist."""


class CrmValidationError(ValueError):
    """A write was rejected; the store is unchanged."""


@dataclass
class CrmObject:
    id: str
    type: ObjectType
    properties: dict[str, str]
    created_at: datetime
    updated_at: datetime
    associations: dict[str, list[str]] = field(default_factory=dict)


class CrmStore:
    """Holds every object in memory. One instance per app; reset() reloads the fixture."""

    def __init__(self, fixture_path: Path = DEFAULT_FIXTURE, clock: Clock = utc_now) -> None:
        self.fixture_path = fixture_path
        self.clock = clock
        self.objects: dict[ObjectType, dict[str, CrmObject]] = {t: {} for t in OBJECT_TYPES}
        self.reset()

    def reset(self) -> None:
        """Reload the fixture, dropping every write. Converts *_days_ago offsets to datetimes."""
        raw = json.loads(self.fixture_path.read_text(encoding="utf-8"))
        now = self.clock()
        objects: dict[ObjectType, dict[str, CrmObject]] = {t: {} for t in OBJECT_TYPES}
        for record in raw["deals"]:
            obj = _load_deal(record, now)
            objects["deals"][obj.id] = obj
        for record in raw["contacts"]:
            obj = _load_contact(record, now)
            objects["contacts"][obj.id] = obj
        for record in raw["notes"]:
            obj = _load_note(record, now)
            objects["notes"][obj.id] = obj
        # Links are declared one way in the fixture (deal->contacts, note->deals/contacts);
        # store them both ways.
        for deal in raw["deals"]:
            for contact_id in deal.get("contacts", []):
                _link(objects, "deals", str(deal["id"]), "contacts", str(contact_id))
        for note in raw["notes"]:
            for to_type in ("deals", "contacts"):
                for to_id in note.get(to_type, []):
                    _link(objects, "notes", str(note["id"]), to_type, str(to_id))
        self.objects = objects

    def list(self, object_type: ObjectType) -> builtins.list[CrmObject]:
        """All objects of a type, ordered by numeric id."""
        return sorted(self._of_type(object_type).values(), key=lambda o: int(o.id))

    def get(self, object_type: ObjectType, object_id: str) -> CrmObject:
        """One object; raises UnknownObjectError."""
        try:
            return self._of_type(object_type)[object_id]
        except KeyError:
            raise UnknownObjectError(f"{object_type}/{object_id}") from None

    def update(
        self, object_type: ObjectType, object_id: str, properties: dict[str, str]
    ) -> CrmObject:
        """Merge properties; bump updated_at and hs_lastmodifieddate (deals) / lastmodifieddate
        (contacts). Raises UnknownObjectError, or CrmValidationError for unknown property names
        (the property must already exist on at least one object of that type)."""
        obj = self.get(object_type, object_id)
        self._validate_properties(object_type, properties)
        read_only = sorted(set(properties) & _read_only_properties(object_type))
        if read_only:
            raise CrmValidationError(f"read-only {object_type} properties: {', '.join(read_only)}")
        now = self.clock()
        obj.properties.update(properties)
        obj.properties[_MODIFIED_PROPERTY[object_type]] = format_ts(now)
        obj.updated_at = now
        return obj

    def create(
        self,
        object_type: ObjectType,
        properties: dict[str, str],
        associations: builtins.list[tuple[ObjectType, str]],
    ) -> CrmObject:
        """Create with the next numeric id; set hs_object_id and create dates; link associations
        both ways. Raises CrmValidationError (unknown property or missing association target);
        nothing is stored on error."""
        existing = self._of_type(object_type)
        self._validate_properties(object_type, properties)
        for to_type, to_id in associations:
            if (object_type, to_type) not in ASSOCIATION_TYPE_IDS:
                raise CrmValidationError(f"cannot associate {object_type} with {to_type}")
            if to_id not in self.objects[to_type]:
                raise CrmValidationError(f"association target {to_type}/{to_id} does not exist")

        now = self.clock()
        stamp = format_ts(now)
        new_id = str(max((int(i) for i in existing), default=_ID_BASE[object_type]) + 1)
        props = dict(properties)
        props["hs_object_id"] = new_id
        props[_CREATED_PROPERTY[object_type]] = stamp
        props[_MODIFIED_PROPERTY[object_type]] = stamp
        if object_type == "notes":
            props.setdefault("hs_timestamp", stamp)
        obj = CrmObject(
            id=new_id, type=object_type, properties=props, created_at=now, updated_at=now
        )
        existing[new_id] = obj
        for to_type, to_id in associations:
            _link(self.objects, object_type, new_id, to_type, to_id)
        return obj

    def _of_type(self, object_type: str) -> dict[str, CrmObject]:
        if object_type not in OBJECT_TYPES:
            raise UnknownObjectError(object_type)
        return self.objects[object_type]

    def _validate_properties(self, object_type: ObjectType, properties: dict[str, str]) -> None:
        known = {name for obj in self.objects[object_type].values() for name in obj.properties}
        unknown = sorted(set(properties) - known)
        if unknown:
            raise CrmValidationError(f"unknown {object_type} properties: {', '.join(unknown)}")
        not_strings = sorted(k for k, v in properties.items() if not isinstance(v, str))
        if not_strings:
            raise CrmValidationError(f"property values must be strings: {', '.join(not_strings)}")


# Next-id floor per type when a type has no objects yet.
_ID_BASE: dict[ObjectType, int] = {"deals": 1000, "contacts": 2000, "notes": 3000}

_CREATED_PROPERTY: dict[ObjectType, str] = {
    "deals": "createdate",
    "contacts": "createdate",
    "notes": "hs_createdate",
}
_MODIFIED_PROPERTY: dict[ObjectType, str] = {
    "deals": "hs_lastmodifieddate",
    "contacts": "lastmodifieddate",
    "notes": "hs_lastmodifieddate",
}


def _read_only_properties(object_type: ObjectType) -> set[str]:
    """Properties HubSpot sets itself; writes to them are rejected."""
    return {"hs_object_id", _CREATED_PROPERTY[object_type], _MODIFIED_PROPERTY[object_type]}


def format_ts(dt: datetime) -> str:
    """ISO-8601 UTC with milliseconds and Z, as HubSpot returns: 2026-12-01T12:00:00.000Z."""
    utc = dt.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S.") + f"{utc.microsecond // 1000:03d}Z"


def _days_ago(now: datetime, days: Any) -> datetime:
    return now - timedelta(days=int(days))


def _string_properties(raw: dict[str, Any]) -> dict[str, str]:
    return {key: str(value) for key, value in raw.items()}


def _load_deal(record: dict[str, Any], now: datetime) -> CrmObject:
    object_id = str(record["id"])
    raw_props = dict(record["properties"])
    closedate_offset = raw_props.pop("closedate_days_from_now", None)
    props = _string_properties(raw_props)
    created = _days_ago(now, record["created_days_ago"])
    modified = _days_ago(now, record["modified_days_ago"])
    if closedate_offset is not None:
        props["closedate"] = format_ts(now + timedelta(days=int(closedate_offset)))
    props["createdate"] = format_ts(created)
    props["hs_lastmodifieddate"] = format_ts(modified)
    props["hs_object_id"] = object_id
    return CrmObject(object_id, "deals", props, created, modified)


def _load_contact(record: dict[str, Any], now: datetime) -> CrmObject:
    object_id = str(record["id"])
    props = _string_properties(record["properties"])
    created = _days_ago(now, record["created_days_ago"])
    modified = _days_ago(now, record["modified_days_ago"])
    props["createdate"] = format_ts(created)
    props["lastmodifieddate"] = format_ts(modified)
    props["hs_object_id"] = object_id
    return CrmObject(object_id, "contacts", props, created, modified)


def _load_note(record: dict[str, Any], now: datetime) -> CrmObject:
    object_id = str(record["id"])
    props = _string_properties(record["properties"])
    timestamp = _days_ago(now, record["timestamp_days_ago"])
    stamp = format_ts(timestamp)
    props["hs_timestamp"] = stamp
    props["hs_createdate"] = stamp
    props["hs_lastmodifieddate"] = stamp
    props["hs_object_id"] = object_id
    return CrmObject(object_id, "notes", props, timestamp, timestamp)


def _link(
    objects: dict[ObjectType, dict[str, CrmObject]],
    from_type: ObjectType,
    from_id: str,
    to_type: ObjectType,
    to_id: str,
) -> None:
    """Add a symmetric association; raises CrmValidationError if either end is missing."""
    source = objects[from_type].get(from_id)
    target = objects[to_type].get(to_id)
    if source is None or target is None:
        raise CrmValidationError(f"association {from_type}/{from_id} -> {to_type}/{to_id}")
    forward = source.associations.setdefault(to_type, [])
    if to_id not in forward:
        forward.append(to_id)
    backward = target.associations.setdefault(from_type, [])
    if from_id not in backward:
        backward.append(from_id)

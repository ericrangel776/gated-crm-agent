"""HubSpot JSON response shapes, built from CrmObjects.

CONTRACT: every function here is pure. app.py decides what to return; this module decides
how it looks on the wire. Nothing here ever reads the fixture's `meta`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from mock_hubspot.store import ASSOCIATION_TYPE_IDS, OBJECT_TYPES, CrmObject, ObjectType, format_ts

# Properties returned when a request names none (HubSpot's defaults per type).
DEFAULT_PROPERTIES: dict[ObjectType, tuple[str, ...]] = {
    "deals": (
        "dealname",
        "amount",
        "dealstage",
        "closedate",
        "pipeline",
        "createdate",
        "hs_lastmodifieddate",
        "hs_object_id",
    ),
    "contacts": (
        "firstname",
        "lastname",
        "email",
        "createdate",
        "lastmodifieddate",
        "hs_object_id",
    ),
    "notes": ("hs_note_body", "hs_timestamp", "hs_object_id"),
}

_SINGULAR: dict[str, str] = {"deals": "deal", "contacts": "contact", "notes": "note"}


def association_label(from_type: str, to_type: str) -> str:
    """v3 inline association type, e.g. deal_to_contact."""
    return f"{_SINGULAR[from_type]}_to_{_SINGULAR[to_type]}"


def _sorted_ids(ids: Iterable[str]) -> list[str]:
    return sorted(ids, key=lambda i: (len(i), i))


def object_json(
    obj: CrmObject,
    properties: Sequence[str] | None = None,
    associations: Sequence[str] | None = None,
) -> dict[str, Any]:
    """One object. `properties` None means the type's default set; names the object lacks
    are omitted. `associations` lists toTypes to inline; empty ones are left out."""
    wanted = DEFAULT_PROPERTIES[obj.type] if properties is None else properties
    body: dict[str, Any] = {
        "id": obj.id,
        "properties": {name: obj.properties[name] for name in wanted if name in obj.properties},
        "createdAt": format_ts(obj.created_at),
        "updatedAt": format_ts(obj.updated_at),
        "archived": False,
    }
    if associations:
        inline: dict[str, Any] = {}
        for to_type in associations:
            if to_type not in OBJECT_TYPES or to_type in inline:
                continue
            ids = obj.associations.get(to_type, [])
            if ids:
                label = association_label(obj.type, to_type)
                inline[to_type] = {"results": [{"id": i, "type": label} for i in _sorted_ids(ids)]}
        if inline:
            body["associations"] = inline
    return body


def list_page(
    results: list[dict[str, Any]], next_after: str | None, next_link: str | None
) -> dict[str, Any]:
    """GET list page; `paging` only when there is a next page."""
    page: dict[str, Any] = {"results": results}
    if next_after is not None:
        nxt: dict[str, str] = {"after": next_after}
        if next_link is not None:
            nxt["link"] = next_link
        page["paging"] = {"next": nxt}
    return page


def search_page(
    total: int, results: list[dict[str, Any]], next_after: str | None
) -> dict[str, Any]:
    """POST search page with `total` (matches before paging)."""
    page: dict[str, Any] = {"total": total, "results": results}
    if next_after is not None:
        page["paging"] = {"next": {"after": next_after}}
    return page


def v4_associations_page(obj: CrmObject, to_type: ObjectType) -> dict[str, Any]:
    """GET /crm/v4/objects/{type}/{id}/associations/{toType}."""
    type_id = ASSOCIATION_TYPE_IDS.get((obj.type, to_type))
    if type_id is None:
        return {"results": []}
    return {
        "results": [
            {
                "toObjectId": int(i),
                "associationTypes": [
                    {"category": "HUBSPOT_DEFINED", "typeId": type_id, "label": None}
                ],
            }
            for i in _sorted_ids(obj.associations.get(to_type, []))
        ]
    }


def error_json(message: str, category: str) -> dict[str, Any]:
    """HubSpot error envelope; a fresh correlationId per error."""
    return {
        "status": "error",
        "message": message,
        "correlationId": str(uuid.uuid4()),
        "category": category,
    }

"""HubSpot CRM clients.

HubSpotClient reads: GET objects, POST search, GET v4 associations. It has no write
methods and is the only HubSpot access agent/policy.py gets (as CrmReader).

HubSpotWriter writes exactly two things: create a note (POST /crm/v3/objects/notes) and
patch a deal (PATCH /crm/v3/objects/deals/{id}). Only agent/executor.py builds one, and
only after a human approved the item. There is no delete, archive or send method on
either class, and there must never be one (CLAUDE.md).

The base URL alone decides mock (http://mock-hubspot:8081) versus real
(https://api.hubapi.com): paths and response shapes are identical.

Errors: non-2xx -> HubSpotError (NotFoundError for 404) from HubSpot's error JSON;
any httpx request failure -> HubSpotError(0, "NETWORK", ...). The bearer token is redacted
from every error message. `may_have_written` marks a write whose outcome is unknown.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, get_args

import httpx

from agent.config import Settings
from agent.errors import ConfigError, HubSpotError, NotFoundError

ObjectType = Literal["deals", "contacts", "notes"]
OBJECT_TYPES: tuple[str, ...] = get_args(ObjectType)

TIMEOUT_SECONDS = 10.0
_REDACTED = "[REDACTED]"
MALFORMED = "MALFORMED_RESPONSE"

# The only deal properties a write may touch (same set as models.DealUpdateProperties).
WRITABLE_DEAL_PROPERTIES = frozenset({"dealname", "amount", "dealstage", "closedate"})
# HUBSPOT_DEFINED association type ids for note -> deal and note -> contact.
NOTE_TO_DEAL = 214
NOTE_TO_CONTACT = 202
# Failures that happen before any request bytes are sent, so nothing can have been written.
_NEVER_SENT = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.UnsupportedProtocol,
    httpx.InvalidURL,
)
_UTC_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,3})?Z"
)


def _malformed(message: str, *, may_have_written: bool = False) -> HubSpotError:
    """A 2xx response whose JSON is not the shape HubSpot documents."""
    return HubSpotError(200, MALFORMED, message, may_have_written=may_have_written)


def _json(response: httpx.Response) -> Any:
    """The decoded body, or None if it is not JSON (or nested too deeply to parse)."""
    try:
        return response.json()
    except (ValueError, RecursionError):
        return None


def _text(response: httpx.Response) -> str:
    """The body as text, or "" if its declared charset cannot decode it."""
    try:
        return response.text
    except (ValueError, LookupError, TypeError):
        return ""


def _section(parent: Mapping[str, Any], key: str) -> dict[str, Any]:
    """The object at `key`. Missing or null means empty; any other type is malformed."""
    value = parent.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _malformed(f"{key} is not an object")
    return value


def _rows(parent: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The `results` list. Missing or null means empty; any other type is malformed."""
    rows = parent.get("results")
    if rows is None:
        return []
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise _malformed("results is not a list of objects")
    return rows


def _next_after(page: Mapping[str, Any]) -> Any:
    """The cursor of the next page, or None on the last one."""
    return _section(_section(page, "paging"), "next").get("after")


def _to_object_id(row: Any) -> str:
    raw = row.get("toObjectId") if isinstance(row, dict) else None
    value = str(raw) if isinstance(raw, int) and not isinstance(raw, bool) else raw
    if not isinstance(value, str) or not (value.isascii() and value.isdigit()):
        raise _malformed("association row has no numeric toObjectId")
    return value


def _check_type(object_type: str) -> None:
    if object_type not in OBJECT_TYPES:
        raise ValueError(f"unknown object type {object_type!r}; expected one of {OBJECT_TYPES}")


def _check_id(object_id: str) -> None:
    """HubSpot ids are ASCII digits; str.isdigit() alone also accepts e.g. '١٢'."""
    if not (object_id.isascii() and object_id.isdigit()):
        raise ValueError(f"object id must be ASCII digits, got {object_id!r}")


def _http_from_settings(s: Settings) -> httpx.Client:
    """httpx.Client with base_url, bearer auth and timeout. ConfigError if no token."""
    if not s.hubspot_token.strip():
        raise ConfigError("HUBSPOT_TOKEN is not set")
    return httpx.Client(
        base_url=s.hubspot_base_url,
        headers={"Authorization": f"Bearer {s.hubspot_token}"},
        timeout=TIMEOUT_SECONDS,
    )


class _HubSpotHttp:
    """Shared transport: one request, HubSpot error mapping, token redaction.

    Subclasses decide which requests exist; this class adds no public methods.
    """

    def __init__(self, http: httpx.Client) -> None:
        self._http = http
        scheme, _, token = http.headers.get("Authorization", "").partition(" ")
        self._secret = token.strip() if scheme.lower() == "bearer" else ""

    def _send(
        self,
        method: Literal["GET", "POST", "PATCH"],
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        is_write = method != "GET"  # search is a POST too, but no caller of it reads the flag
        try:
            response = self._http.request(method, path, params=params, json=json)
        except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError) as exc:
            detail = f"{type(exc).__name__}: {exc}"
            raise HubSpotError(
                0,
                "NETWORK",
                self._redact(detail),
                may_have_written=is_write and not isinstance(exc, _NEVER_SENT),
            ) from None
        if not response.is_success:
            raise self._error(response, may_have_written=is_write and response.is_server_error)
        data = _json(response)
        if not isinstance(data, dict):
            message = self._redact(_text(response))[:200]
            raise HubSpotError(response.status_code, "UNKNOWN", message, may_have_written=is_write)
        return data

    def _error(self, response: httpx.Response, *, may_have_written: bool) -> HubSpotError:
        status = response.status_code
        data = _json(response)
        # Redact before truncating so a token cut at the boundary cannot leak partially.
        fallback = self._redact(_text(response))[:200]
        if isinstance(data, dict):
            category = self._redact(str(data.get("category") or "UNKNOWN"))
            message = self._redact(str(data["message"])) if data.get("message") else fallback
        else:
            category, message = "UNKNOWN", fallback
        cls = NotFoundError if status == 404 else HubSpotError
        return cls(status, category, message, may_have_written=may_have_written)

    def _redact(self, text: str) -> str:
        return text.replace(self._secret, _REDACTED) if self._secret else text


class HubSpotClient(_HubSpotHttp):
    """Read-only HubSpot client over an httpx.Client that already has base_url and auth."""

    @classmethod
    def from_settings(cls, s: Settings) -> HubSpotClient:
        """Build the httpx.Client from settings. ConfigError if the token is empty."""
        return cls(_http_from_settings(s))

    def get_object(
        self,
        object_type: ObjectType,
        object_id: str,
        *,
        properties: Sequence[str] | None = None,
        associations: Sequence[ObjectType] | None = None,
    ) -> dict[str, Any]:
        """GET /crm/v3/objects/{type}/{id}. None means HubSpot's defaults / no associations."""
        _check_type(object_type)
        _check_id(object_id)
        params: dict[str, str] = {}
        if properties is not None:
            params["properties"] = ",".join(properties)
        if associations:
            for to_type in associations:
                _check_type(to_type)
            params["associations"] = ",".join(associations)
        obj = self._get(f"/crm/v3/objects/{object_type}/{object_id}", params)
        if not isinstance(obj.get("properties"), dict):
            raise _malformed("object has no properties map")
        if associations:
            linked = _section(obj, "associations")
            obj["associations"] = {t: {"results": _rows(_section(linked, t))} for t in associations}
        return obj

    def search(self, object_type: ObjectType, body: Mapping[str, Any]) -> dict[str, Any]:
        """POST /crm/v3/objects/{type}/search with `body` as-is (filters, limit, after...)."""
        _check_type(object_type)
        page = self._send("POST", f"/crm/v3/objects/{object_type}/search", json=dict(body))
        results = page.get("results")
        if not isinstance(results, list) or not all(
            isinstance(r, dict) and isinstance(r.get("properties"), dict) for r in results
        ):
            raise _malformed("search results are not a list of objects")
        if _next_after(page) is None:
            page.pop("paging", None)  # so callers never meet a null inside it
        return page

    def associated_ids(
        self, object_type: ObjectType, object_id: str, to_type: ObjectType
    ) -> list[str]:
        """GET v4 associations, following paging; toObjectId values as strings."""
        _check_type(object_type)
        _check_type(to_type)
        _check_id(object_id)
        path = f"/crm/v4/objects/{object_type}/{object_id}/associations/{to_type}"
        ids: list[str] = []
        params: dict[str, str] = {}
        while True:
            page = self._get(path, params)
            ids.extend(_to_object_id(r) for r in _rows(page))
            after = _next_after(page)
            if after is None:
                return ids
            params = {"after": str(after)}

    def close(self) -> None:
        self._http.close()

    # ------------------------------------------------------------ internals

    def _get(self, path: str, params: Mapping[str, str]) -> dict[str, Any]:
        return self._send("GET", path, params=params)


class HubSpotWriter(_HubSpotHttp):
    """The two HubSpot writes the agent can ever make. Built only by agent/executor.py.

    Inputs are checked again here (ids, property allowlist, value types) even though the
    executor re-validates the approved payload: a bug upstream must not reach HubSpot.
    """

    @classmethod
    def from_settings(cls, s: Settings) -> HubSpotWriter:
        """Build the httpx.Client from settings. ConfigError if the token is empty."""
        return cls(_http_from_settings(s))

    def create_note(
        self, body: str, *, deal_id: str | None, contact_id: str | None, timestamp: str
    ) -> str:
        """POST one note associated to the deal and/or contact. Returns the new note id."""
        if not body.strip():
            raise ValueError("note body must not be blank")
        if not _UTC_TIMESTAMP.fullmatch(timestamp):
            raise ValueError("timestamp must be UTC ISO-8601 like 2026-12-21T16:00:00.250Z")
        associations: list[dict[str, Any]] = []
        for object_id, type_id in ((deal_id, NOTE_TO_DEAL), (contact_id, NOTE_TO_CONTACT)):
            if object_id is None:
                continue
            _check_id(object_id)
            associations.append(
                {
                    "to": {"id": object_id},
                    "types": [
                        {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": type_id}
                    ],
                }
            )
        if not associations:
            raise ValueError("a note needs a deal_id, a contact_id or both")
        created = self._send(
            "POST",
            "/crm/v3/objects/notes",
            json={
                "properties": {"hs_note_body": body, "hs_timestamp": timestamp},
                "associations": associations,
            },
        )
        try:
            return _to_object_id({"toObjectId": created.get("id")})
        except HubSpotError:
            raise _malformed("created note has no numeric id", may_have_written=True) from None

    def update_deal(self, deal_id: str, properties: Mapping[str, str]) -> dict[str, str | None]:
        """PATCH exactly `properties` on one deal. Returns those keys as HubSpot stored them
        (None for a key the response leaves out)."""
        _check_id(deal_id)
        if not properties:
            raise ValueError("update at least one property")
        outside = sorted(set(properties) - WRITABLE_DEAL_PROPERTIES)
        if outside:
            raise ValueError(f"deal properties not writable: {', '.join(outside)}")
        if not all(isinstance(v, str) for v in properties.values()):
            raise ValueError("deal property values must be strings")
        updated = self._send(
            "PATCH", f"/crm/v3/objects/deals/{deal_id}", json={"properties": dict(properties)}
        )
        stored = updated.get("properties")
        if not isinstance(stored, dict):
            raise _malformed("updated deal has no properties map", may_have_written=True)
        return {k: stored.get(k) for k in properties}

    def close(self) -> None:
        self._http.close()

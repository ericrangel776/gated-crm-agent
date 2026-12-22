"""HubSpot CRM read client: GET objects, POST search, GET v4 associations.

The base URL alone decides mock (http://mock-hubspot:8081) versus real
(https://api.hubapi.com): paths and response shapes are identical. Only GET requests and
POST .../search are ever sent; this module has no write methods. CRM writes are proposals
that go through agent/policy.py, never through here.

Errors: non-2xx -> HubSpotError (NotFoundError for 404) from HubSpot's error JSON;
transport failures -> HubSpotError(0, "NETWORK", ...). The bearer token is redacted from
every error message.
"""

from __future__ import annotations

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


def _malformed(message: str) -> HubSpotError:
    """A 2xx response whose JSON is not the shape HubSpot documents."""
    return HubSpotError(200, MALFORMED, message)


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


class HubSpotClient:
    """Read-only HubSpot client over an httpx.Client that already has base_url and auth."""

    def __init__(self, http: httpx.Client) -> None:
        self._http = http
        scheme, _, token = http.headers.get("Authorization", "").partition(" ")
        self._secret = token.strip() if scheme.lower() == "bearer" else ""

    @classmethod
    def from_settings(cls, s: Settings) -> HubSpotClient:
        """Build the httpx.Client from settings. ConfigError if the token is empty."""
        if not s.hubspot_token.strip():
            raise ConfigError("HUBSPOT_TOKEN is not set")
        http = httpx.Client(
            base_url=s.hubspot_base_url,
            headers={"Authorization": f"Bearer {s.hubspot_token}"},
            timeout=TIMEOUT_SECONDS,
        )
        return cls(http)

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
            ids.extend(_to_object_id(r) for r in page.get("results", []))
            after = page.get("paging", {}).get("next", {}).get("after")
            if after is None:
                return ids
            params = {"after": str(after)}

    def close(self) -> None:
        self._http.close()

    # ------------------------------------------------------------ internals

    def _get(self, path: str, params: Mapping[str, str]) -> dict[str, Any]:
        return self._send("GET", path, params=params)

    def _send(
        self,
        method: Literal["GET", "POST"],
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            response = self._http.request(method, path, params=params, json=json)
        except httpx.TransportError as exc:
            detail = f"{type(exc).__name__}: {exc}"
            raise HubSpotError(0, "NETWORK", self._redact(detail)) from None
        if not response.is_success:
            raise self._error(response)
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            message = self._redact(response.text)[:200]
            raise HubSpotError(response.status_code, "UNKNOWN", message)
        return data

    def _error(self, response: httpx.Response) -> HubSpotError:
        status = response.status_code
        try:
            data = response.json()
        except ValueError:
            data = None
        # Redact before truncating so a token cut at the boundary cannot leak partially.
        fallback = self._redact(response.text)[:200]
        if isinstance(data, dict):
            category = self._redact(str(data.get("category") or "UNKNOWN"))
            message = self._redact(str(data["message"])) if data.get("message") else fallback
        else:
            category, message = "UNKNOWN", fallback
        cls = NotFoundError if status == 404 else HubSpotError
        return cls(status, category, message)

    def _redact(self, text: str) -> str:
        return text.replace(self._secret, _REDACTED) if self._secret else text

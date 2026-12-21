"""Mock HubSpot CRM HTTP API (FastAPI). Paths and shapes match api.hubapi.com.

CONTRACT: create_app() builds a fresh CrmStore, so every app instance (and every test) starts
from the fixture. Only reads, PATCH deals and POST notes exist; there is no DELETE route.
Errors always use HubSpot's envelope (shapes.error_json). The fixture's `meta` is never served.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import Body, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from mock_hubspot import shapes
from mock_hubspot.search import SearchValidationError, search
from mock_hubspot.store import (
    DEFAULT_FIXTURE,
    OBJECT_TYPES,
    Clock,
    CrmObject,
    CrmStore,
    CrmValidationError,
    ObjectType,
    UnknownObjectError,
    utc_now,
)

LIST_DEFAULT_LIMIT = 10
LIST_MAX_LIMIT = 100
SEARCH_DEFAULT_LIMIT = 10
SEARCH_MAX_LIMIT = 200

# POST notes associationTypeId -> target object type.
NOTE_ASSOCIATION_TARGETS: dict[int, ObjectType] = {214: "deals", 202: "contacts"}

NOT_FOUND_MESSAGE = "Object not found. objectId are usually numeric."
AUTH_MESSAGE = "Authentication credentials not found. Send Authorization: Bearer <token>."

CsvParam = Annotated[list[str] | None, Query()]


class ApiValidationError(ValueError):
    """A request parameter or body broke the API's rules -> 400 VALIDATION_ERROR."""


def _error(status: int, message: str, category: str) -> JSONResponse:
    return JSONResponse(shapes.error_json(message, category), status_code=status)


def _csv(values: list[str] | None) -> list[str] | None:
    """`?properties=a,b&properties=c` -> [a, b, c]; absent -> None."""
    if values is None:
        return None
    return [part.strip() for value in values for part in value.split(",") if part.strip()]


def _object_type(raw: str) -> ObjectType:
    for object_type in OBJECT_TYPES:
        if raw == object_type:
            return object_type
    raise UnknownObjectError(raw)


def _is_ascii_digits(text: str) -> bool:
    """str.isdigit() also accepts digits like '٣' or '³'; HubSpot ids and cursors are ASCII."""
    return text.isascii() and text.isdigit()


def _check_id(object_id: str) -> str:
    if not _is_ascii_digits(object_id):
        raise UnknownObjectError(object_id)
    return object_id


def _limit(raw: Any, default: int, maximum: int) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int | str):
        raise ApiValidationError("limit must be an integer")
    if isinstance(raw, str) and not _is_ascii_digits(raw.removeprefix("-")):
        raise ApiValidationError("limit must be an integer")
    try:
        value = int(raw)
    except ValueError:
        raise ApiValidationError("limit must be an integer") from None
    if not 1 <= value <= maximum:
        raise ApiValidationError(f"limit must be between 1 and {maximum}, got {value}")
    return value


def _offset(raw: Any) -> int:
    if raw is None:
        return 0
    text = str(raw) if isinstance(raw, int) and not isinstance(raw, bool) else raw
    if not isinstance(text, str) or not _is_ascii_digits(text):
        raise ApiValidationError(f"after must be a numeric paging cursor, got {raw!r}")
    return int(text)


def _page(objects: list[CrmObject], offset: int, limit: int) -> tuple[list[CrmObject], str | None]:
    chunk = objects[offset : offset + limit]
    end = offset + limit
    return chunk, (str(end) if end < len(objects) else None)


def _bearer_token(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _note_associations(raw: Any) -> list[tuple[ObjectType, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ApiValidationError("associations must be a list")
    result: list[tuple[ObjectType, str]] = []
    for i, item in enumerate(raw):
        where = f"associations[{i}]"
        to = item.get("to") if isinstance(item, dict) else None
        to_id = to.get("id") if isinstance(to, dict) else None
        if isinstance(to_id, int) and not isinstance(to_id, bool):
            to_id = str(to_id)
        if not isinstance(to_id, str) or not to_id:
            raise ApiValidationError(f"{where}.to.id is required")
        types = item.get("types")
        if not isinstance(types, list) or not types:
            raise ApiValidationError(f"{where}.types must be a non-empty list")
        for j, spec in enumerate(types):
            type_id = spec.get("associationTypeId") if isinstance(spec, dict) else None
            if type(type_id) is not int or type_id not in NOTE_ASSOCIATION_TARGETS:
                raise ApiValidationError(
                    f"{where}.types[{j}]: unsupported associationTypeId {type_id!r} "
                    "(214 note->deal, 202 note->contact)"
                )
            result.append((NOTE_ASSOCIATION_TARGETS[type_id], to_id))
    return result


def _write_properties(body: Any) -> dict[str, str]:
    if not isinstance(body, dict):
        raise ApiValidationError("request body must be a JSON object")
    properties = body.get("properties")
    if not isinstance(properties, dict):
        raise ApiValidationError("properties must be an object")
    return properties


def _response_properties(object_type: ObjectType, written: dict[str, str]) -> list[str]:
    """Writes echo the default set plus every property the caller sent."""
    defaults = list(shapes.DEFAULT_PROPERTIES[object_type])
    return defaults + [name for name in written if name not in defaults]


def create_app(fixture_path: Path = DEFAULT_FIXTURE, clock: Clock = utc_now) -> FastAPI:
    """Build the mock with its own in-memory store."""
    store = CrmStore(fixture_path, clock=clock)
    app = FastAPI(title="mock-hubspot")

    # ------------------------------------------------------------ errors and auth

    @app.middleware("http")
    async def require_bearer(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path.startswith("/crm/") and not _bearer_token(request):
            return _error(401, AUTH_MESSAGE, "INVALID_AUTHENTICATION")
        return await call_next(request)

    @app.exception_handler(UnknownObjectError)
    async def not_found(_: Request, __: Exception) -> JSONResponse:
        return _error(404, NOT_FOUND_MESSAGE, "OBJECT_NOT_FOUND")

    @app.exception_handler(CrmValidationError)
    @app.exception_handler(SearchValidationError)
    @app.exception_handler(ApiValidationError)
    async def bad_request(_: Request, exc: Exception) -> JSONResponse:
        return _error(400, str(exc), "VALIDATION_ERROR")

    @app.exception_handler(RequestValidationError)
    async def bad_request_shape(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, RequestValidationError)
        details = "; ".join(
            f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', '')}"
            for e in exc.errors()
        )
        return _error(400, f"Invalid request: {details}", "VALIDATION_ERROR")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, StarletteHTTPException)
        if exc.status_code == 404:
            return _error(404, NOT_FOUND_MESSAGE, "OBJECT_NOT_FOUND")
        if exc.status_code == 405:
            return _error(405, "Method not allowed on this path.", "METHOD_NOT_ALLOWED")
        return _error(exc.status_code, str(exc.detail), "ERROR")

    # ------------------------------------------------------------ mock-only routes

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/_mock/reset")
    def reset() -> dict[str, Any]:
        store.reset()
        return {"status": "reset", "counts": {t: len(store.objects[t]) for t in OBJECT_TYPES}}

    # ------------------------------------------------------------ v3 objects

    @app.get("/crm/v3/objects/{object_type}")
    def list_objects(
        request: Request,
        object_type: str,
        limit: str | None = None,
        after: str | None = None,
        properties: CsvParam = None,
        associations: CsvParam = None,
        archived: bool = False,
    ) -> dict[str, Any]:
        kind = _object_type(object_type)
        page_size = _limit(limit, LIST_DEFAULT_LIMIT, LIST_MAX_LIMIT)
        offset = _offset(after)
        objects = [] if archived else store.list(kind)
        chunk, next_after = _page(objects, offset, page_size)
        link = (
            str(request.url.include_query_params(after=next_after, limit=page_size))
            if next_after is not None
            else None
        )
        props, assocs = _csv(properties), _csv(associations)
        results = [shapes.object_json(o, props, assocs) for o in chunk]
        return shapes.list_page(results, next_after, link)

    @app.get("/crm/v3/objects/{object_type}/{object_id}")
    def get_object(
        object_type: str,
        object_id: str,
        properties: CsvParam = None,
        associations: CsvParam = None,
    ) -> dict[str, Any]:
        obj = store.get(_object_type(object_type), _check_id(object_id))
        return shapes.object_json(obj, _csv(properties), _csv(associations))

    @app.post("/crm/v3/objects/{object_type}/search")
    def search_objects(object_type: str, body: Annotated[Any, Body()] = None) -> dict[str, Any]:
        kind = _object_type(object_type)
        request_body: Any = {} if body is None else body
        if not isinstance(request_body, dict):
            raise ApiValidationError("request body must be a JSON object")
        page_size = _limit(request_body.get("limit"), SEARCH_DEFAULT_LIMIT, SEARCH_MAX_LIMIT)
        offset = _offset(request_body.get("after"))
        props = request_body.get("properties")
        if props is not None and (
            not isinstance(props, list) or not all(isinstance(p, str) for p in props)
        ):
            raise ApiValidationError("properties must be a list of strings")
        objects = store.list(kind)
        known = {name for obj in objects for name in obj.properties}
        matched = search(kind, objects, request_body, known)
        chunk, next_after = _page(matched, offset, page_size)
        results = [shapes.object_json(o, props) for o in chunk]
        return shapes.search_page(len(matched), results, next_after)

    @app.patch("/crm/v3/objects/deals/{object_id}")
    def update_deal(object_id: str, body: Annotated[Any, Body()]) -> dict[str, Any]:
        properties = _write_properties(body)
        obj = store.update("deals", _check_id(object_id), properties)
        return shapes.object_json(obj, _response_properties("deals", properties))

    @app.post("/crm/v3/objects/notes", status_code=201)
    def create_note(body: Annotated[Any, Body()]) -> dict[str, Any]:
        properties = _write_properties(body)
        links = _note_associations(body.get("associations"))
        obj = store.create("notes", properties, links)
        return shapes.object_json(obj, _response_properties("notes", properties))

    # ------------------------------------------------------------ v4 associations

    @app.get("/crm/v4/objects/{object_type}/{object_id}/associations/{to_type}")
    def list_associations(object_type: str, object_id: str, to_type: str) -> dict[str, Any]:
        obj = store.get(_object_type(object_type), _check_id(object_id))
        return shapes.v4_associations_page(obj, _object_type(to_type))

    return app


app = create_app()

"""HTTP API for the agent: health check and the human approval queue.

    GET  /approvals?status=pending&limit=50   pending items, oldest first
    GET  /approvals/{id}                      one item
    POST /approvals/{id}/approve              decide, audit, then execute (synchronously)
    POST /approvals/{id}/reject               decide, audit

Approve/reject take `X-Approver` (who decides) and a DecisionInput body
(`expected_version`, optional `reason`).

DEV ONLY: X-Approver is NOT authenticated. Anyone who can reach this port can approve.
Real auth comes with the dashboard; do not expose this service until then.

Status codes: 400 bad X-Approver or unsupported status filter; 404 unknown id; 409 the
item moved on (body has the current item); 422 bad body; 503 store down or HubSpot not
configured. A write that HubSpot refuses is 200 with status `failed`: the decision
worked, and the item says what happened. Error bodies never carry exception text.

There is no route that deletes or edits anything, and CRM writes happen only inside
agent/executor.py.
"""

from __future__ import annotations

import functools
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Protocol

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from agent.config import load_settings
from agent.errors import ConfigError, ConflictError, StoreError
from agent.executor import Executor
from agent.ids import new_ulid, utc_iso
from agent.models import Approval, AuditEvent, DecisionInput
from agent.store import Store

log = logging.getLogger(__name__)

# What a path id may look like (ULIDs, and the it-<uuid> ids integration tests use).
_APPROVAL_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# Printable ASCII, no tabs or control characters.
_APPROVER = re.compile(r"[\x20-\x7e]{1,64}")


class ApprovalQueue(Protocol):
    """What the API needs from the store (Store satisfies it)."""

    def get_approval(self, approval_id: str) -> Approval | None: ...

    def list_pending(self, limit: int = 50) -> list[Approval]: ...

    def decide(
        self,
        approval_id: str,
        status: Literal["approved", "rejected"],
        decided_by: str,
        expected_version: int,
        reason: str | None = None,
        *,
        now: datetime | None = None,
    ) -> Approval: ...

    def append_event(self, event: AuditEvent) -> None: ...


class _HttpError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@functools.cache
def _default_store() -> Store:
    return Store.from_settings(load_settings())


@functools.cache
def _default_executor() -> Executor:
    return Executor.from_settings(load_settings())  # ConfigError if no token: not cached


def get_store() -> ApprovalQueue:
    return _default_store()


def get_executor() -> Executor:
    return _default_executor()


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    log.warning("X-Approver is unauthenticated: approvals API is for local development only")
    yield


app = FastAPI(title="gated-crm-agent", lifespan=_lifespan)


@app.exception_handler(_HttpError)
async def _http_error(_: Request, exc: _HttpError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"detail": exc.detail})


@app.exception_handler(StoreError)
async def _store_down(_: Request, exc: StoreError) -> JSONResponse:
    log.error("store error: %s", type(exc).__name__)
    return JSONResponse(status_code=503, content={"detail": "approval store unavailable"})


@app.exception_handler(ConfigError)
async def _not_configured(_: Request, exc: ConfigError) -> JSONResponse:
    log.error("not configured: %s", exc)
    return JSONResponse(status_code=503, content={"detail": "HubSpot is not configured"})


@app.exception_handler(RequestValidationError)
async def _invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's 422 without the echoed input, which may not be encodable (NaN, a lone
    surrogate) and would turn the 422 into a 500."""
    detail = [
        {"type": e["type"], "loc": [_ascii(part) for part in e["loc"]], "msg": _ascii(e["msg"])}
        for e in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": detail})


StoreDep = Annotated[ApprovalQueue, Depends(get_store)]
ApproverHeader = Annotated[str | None, Header(alias="X-Approver")]


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness probe used by docker compose and the smoke test."""
    return {"status": "ok"}


@app.get("/approvals")
def list_approvals(
    store: StoreDep,
    status: str = "pending",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> dict[str, Any]:
    if status != "pending":
        raise _HttpError(400, "only status=pending is supported")
    return {"results": [a.model_dump() for a in store.list_pending(limit=limit)]}


@app.get("/approvals/{approval_id}")
def get_approval(approval_id: str, store: StoreDep) -> dict[str, Any]:
    return _existing(store, approval_id).model_dump()


@app.post("/approvals/{approval_id}/approve", response_model=None)
def approve(
    approval_id: str,
    decision: DecisionInput,
    store: StoreDep,
    executor: Annotated[Executor, Depends(get_executor)],
    x_approver: ApproverHeader = None,
) -> dict[str, Any] | JSONResponse:
    approver = _approver(x_approver)
    _existing(store, approval_id)
    try:
        decided = store.decide(
            approval_id, "approved", approver, decision.expected_version, decision.reason
        )
    except ConflictError:
        return _conflict(store, approval_id)
    # No audit record of the decision -> no CRM write. The item stays `approved`.
    _audit_decision(store, decided, approver)
    try:
        return executor.run(decided, approver).model_dump()
    except ConflictError:
        return _conflict(store, approval_id)


@app.post("/approvals/{approval_id}/reject", response_model=None)
def reject(
    approval_id: str,
    decision: DecisionInput,
    store: StoreDep,
    x_approver: ApproverHeader = None,
) -> dict[str, Any] | JSONResponse:
    approver = _approver(x_approver)
    _existing(store, approval_id)
    try:
        decided = store.decide(
            approval_id, "rejected", approver, decision.expected_version, decision.reason
        )
    except ConflictError:
        return _conflict(store, approval_id)
    _audit_decision(store, decided, approver)
    return decided.model_dump()


# ------------------------------------------------------------ helpers


def _ascii(value: str | int) -> str | int:
    if isinstance(value, int):
        return value
    return value.encode("ascii", "backslashreplace").decode("ascii")


def _approver(raw: str | None) -> str:
    value = (raw or "").strip()
    if not _APPROVER.fullmatch(value):
        raise _HttpError(400, "X-Approver header is required: 1-64 printable ASCII characters")
    return value


def _existing(store: ApprovalQueue, approval_id: str) -> Approval:
    approval = store.get_approval(approval_id) if _APPROVAL_ID.fullmatch(approval_id) else None
    if approval is None:
        raise _HttpError(404, "approval not found")
    return approval


def _conflict(store: ApprovalQueue, approval_id: str) -> JSONResponse:
    current = store.get_approval(approval_id)
    return JSONResponse(
        status_code=409,
        content={
            "detail": "approval changed since you loaded it (status or version)",
            "approval": None if current is None else current.model_dump(),
        },
    )


def _audit_decision(store: ApprovalQueue, decided: Approval, approver: str) -> None:
    store.append_event(
        AuditEvent(
            run_id=decided.run_id,
            sk=AuditEvent.make_sk(utc_iso(datetime.now(UTC)), new_ulid()),
            event_type="approval_decided",
            actor=approver,
            tool=decided.tool,
            approval_id=decided.approval_id,
            object_ref=decided.object_ref,
            detail={
                "decision": decided.status,
                "reason": decided.reason,
                "version": decided.version,
            },
        )
    )

"""Runs one approved item against HubSpot, at most once.

The only module that builds a HubSpotWriter. Called by agent/api.py right after a human
approved an item (Store.decide); nothing else calls it, and nothing retries it.

Order for a write (propose_note, propose_deal_update):
1. Re-validate the stored payload. Invalid -> `failed` ("invalid payload"), no HTTP.
2. `mark_executing` BEFORE any HTTP call. If that loses a race, ConflictError propagates
   and nothing is written. An item left in `executing` is never re-run by anything.
3. Deal updates only: re-read the deal; if a proposed key changed since the proposal,
   `failed` ("stale: ..."), no PATCH.
4. Write once. HubSpot error -> `failed` ("hubspot: <CATEGORY>"), never retried.
5. `mark_executed` with the result. If the store is down here the write already
   happened: audit it anyway (best effort) and re-raise, leaving the item `executing`.

draft_email is never sent and never written: approved -> executed with DRAFT_RESULT.

Only status codes and safe category names from HubSpot errors are stored, never their
message text (it can echo CRM data). Invalid payloads are described by field name only.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, Protocol

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError, model_validator
from pydantic_core import PydanticCustomError

from agent.config import Settings
from agent.errors import HubSpotError, StoreError
from agent.hubspot import HubSpotClient, HubSpotWriter
from agent.ids import new_ulid, utc_iso
from agent.models import (
    Approval,
    AuditEvent,
    CrmId,
    DealUpdateProperties,
    EventType,
    NoteBody,
    ProposeNoteInput,
    Subject,
)

# Reused so the executor stores exactly what Policy considers safe to store.
from agent.policy import CrmReader, Policy, _validation_errors
from agent.store import Store

log = logging.getLogger(__name__)

DRAFT_RESULT: dict[str, Any] = {"note": "draft stored for manual send"}
STALE = "stale: deal changed since proposal"
INVALID_PAYLOAD = "invalid payload"
WRITER_REFUSED = "refused: write rejected by HubSpotWriter"


class ApprovalStore(Protocol):
    """The store calls the executor makes (Store satisfies it)."""

    def mark_executing(self, approval_id: str, expected_version: int) -> Approval: ...

    def mark_executed(
        self, approval_id: str, expected_version: int, result: Mapping[str, Any]
    ) -> Approval: ...

    def mark_failed(
        self,
        approval_id: str,
        expected_version: int,
        reason: str,
        result: Mapping[str, Any] | None = None,
    ) -> Approval: ...

    def append_event(self, event: AuditEvent) -> None: ...


class CrmWriter(Protocol):
    """The two writes (HubSpotWriter satisfies it)."""

    def create_note(
        self, body: str, *, deal_id: str | None, contact_id: str | None, timestamp: str
    ) -> str: ...

    def update_deal(self, deal_id: str, properties: Mapping[str, str]) -> dict[str, str | None]: ...


# ------------------------------------------------------------ stored payload shapes
# What agent/policy.py `_propose` writes into Approval.payload, checked again here.

_STRICT = ConfigDict(extra="forbid", strict=True, frozen=True)
EmailAddress = Annotated[
    str, StringConstraints(min_length=3, max_length=320, pattern=r"^[^\r\n]+$")
]


class _DealPayload(BaseModel):
    model_config = _STRICT

    deal_id: CrmId
    proposed: DealUpdateProperties
    current: dict[str, str | None]

    @model_validator(mode="after")
    def _current_matches_proposed(self) -> _DealPayload:
        if set(self.current) != set(self.proposed.changes()):
            raise PydanticCustomError("current_keys", "current must have exactly the proposed keys")
        return self


class _DraftPayload(BaseModel):
    model_config = _STRICT

    contact_id: CrmId
    to: EmailAddress
    subject: Subject
    body: NoteBody


_PAYLOADS: dict[str, type[BaseModel]] = {
    "propose_note": ProposeNoteInput,
    "propose_deal_update": _DealPayload,
    "draft_email": _DraftPayload,
}


class _Stale(Exception):
    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__(STALE)
        self.result = result


def _utc_now() -> datetime:
    return datetime.now(UTC)


class Executor:
    """Executes approved items. One instance can run many items; it holds no item state."""

    def __init__(
        self,
        store: ApprovalStore,
        reader: CrmReader,
        writer: CrmWriter,
        *,
        clock: Callable[[], datetime] = _utc_now,
        new_id: Callable[[], str] = new_ulid,
    ) -> None:
        self._store = store
        self._reader = reader
        self._writer = writer
        self._clock = clock
        self._new_id = new_id

    @classmethod
    def from_settings(cls, s: Settings) -> Executor:
        return cls(
            Store.from_settings(s), HubSpotClient.from_settings(s), HubSpotWriter.from_settings(s)
        )

    def run(self, approval: Approval, actor: str) -> Approval:
        """Execute one `approved` item; returns it as `executed` or `failed`.

        Raises ValueError if it is not `approved` (nothing is called), ConflictError if
        another caller moved it first (nothing is written), StoreError if the store fails.
        """
        if approval.status != "approved":
            raise ValueError(f"only approved items run, got {approval.status!r}")
        if not actor.strip():
            raise ValueError("actor must not be blank")
        try:
            args = _PAYLOADS[approval.tool].model_validate(approval.payload)
        except ValidationError as exc:
            errors = {"errors": _validation_errors(exc)}
            return self._fail(approval, actor, approval.version, INVALID_PAYLOAD, errors)

        if isinstance(args, _DraftPayload):
            done = self._store.mark_executed(approval.approval_id, approval.version, DRAFT_RESULT)
            self._event(approval, actor, "write_executed", {"result": DRAFT_RESULT})
            return done

        executing = self._store.mark_executing(approval.approval_id, approval.version)
        try:
            result = self._write(args)
        except _Stale as stale:
            return self._fail(approval, actor, executing.version, STALE, stale.result)
        except HubSpotError as exc:
            detail = Policy._hubspot_detail(exc)  # status + safe category, no message text
            reason = f"hubspot: {detail['category']}"
            return self._fail(approval, actor, executing.version, reason, detail)
        except ValueError:
            return self._fail(approval, actor, executing.version, WRITER_REFUSED, None)

        try:
            done = self._store.mark_executed(approval.approval_id, executing.version, result)
        except StoreError:
            # The write happened. Record it if we can; the item stays `executing`.
            detail = {"result": result, "status_update_failed": True}
            try:
                self._event(approval, actor, "write_executed", detail)
            except StoreError:
                log.error("write for approval %s not audited", approval.approval_id)
            raise
        self._event(approval, actor, "write_executed", {"result": result})
        return done

    # ------------------------------------------------------------ internals

    def _write(self, args: BaseModel) -> dict[str, Any]:
        match args:
            case ProposeNoteInput():
                note_id = self._writer.create_note(
                    args.body,
                    deal_id=args.deal_id,
                    contact_id=args.contact_id,
                    timestamp=utc_iso(self._clock()),
                )
                return {"note_id": note_id}
            case _DealPayload():
                changes = args.proposed.changes()
                keys = list(changes)
                deal = self._reader.get_object("deals", args.deal_id, properties=keys)
                props = deal.get("properties") or {}
                now = {k: props.get(k) for k in keys}
                then = {k: args.current[k] for k in keys}
                if now != then:
                    raise _Stale({"current_then": then, "current_now": now})
                written = self._writer.update_deal(args.deal_id, changes)
                return {"deal_id": args.deal_id, "written": written}
        raise TypeError(f"no write for {type(args).__name__}")

    def _fail(
        self,
        approval: Approval,
        actor: str,
        version: int,
        reason: str,
        result: dict[str, Any] | None,
    ) -> Approval:
        done = self._store.mark_failed(approval.approval_id, version, reason, result)
        self._event(approval, actor, "write_failed", {"reason": reason, "result": result})
        return done

    def _event(
        self, approval: Approval, actor: str, event_type: EventType, detail: dict[str, Any]
    ) -> None:
        self._store.append_event(
            AuditEvent(
                run_id=approval.run_id,
                sk=AuditEvent.make_sk(utc_iso(self._clock()), self._new_id()),
                event_type=event_type,
                actor=actor,
                tool=approval.tool,
                approval_id=approval.approval_id,
                object_ref=approval.object_ref,
                detail=detail,
            )
        )

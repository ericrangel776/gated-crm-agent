"""Pydantic models shared by the agent: approval items, audit events, tool inputs.

Approval and AuditEvent mirror the DynamoDB items in docs/specs/week0-scaffold.md.
Tool input models (added with policy.py) live below them.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

# pending -> rejected | approved -> executing -> executed | failed
# draft_email skips executing: approved -> executed (nothing is sent).
ApprovalStatus = Literal["pending", "approved", "rejected", "executing", "executed", "failed"]
GatedTool = Literal["propose_note", "propose_deal_update", "draft_email"]
EventType = Literal[
    "tool_call",
    "tool_rejected",
    "tool_error",
    "approval_requested",
    "approval_decided",
    "write_executed",
    "write_failed",
    "run_started",
    "run_finished",
]


class Approval(BaseModel):
    """One proposed write waiting for (or past) a human decision."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    approval_id: str
    status: ApprovalStatus
    created_at: str
    tool: GatedTool
    payload: dict[str, Any]
    object_ref: str | None = None
    run_id: str
    requested_by: str
    decided_by: str | None = None
    decided_at: str | None = None
    version: int = Field(default=1, ge=1)
    reason: str | None = None
    result: dict[str, Any] | None = None
    # Which Store call made the last status change (see agent/store.py). Not a credential.
    transition_id: str | None = None


class AuditEvent(BaseModel):
    """One append-only audit log entry. `sk` is `<ts>#<event_id>`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    sk: str
    event_type: EventType
    actor: str
    tool: str | None = None
    approval_id: str | None = None
    object_ref: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def make_sk(cls, ts: str, event_id: str) -> str:
        return f"{ts}#{event_id}"


# ---------------------------------------------------------------- tool inputs
#
# Every tool input forbids extra keys and is strict (no str->int or int->str coercion).
# Ids are ASCII digits only, so nothing the model sends can change a URL path.

DealStage = Literal[
    "appointmentscheduled",
    "qualifiedtobuy",
    "presentationscheduled",
    "decisionmakerboughtin",
    "contractsent",
    "closedwon",
    "closedlost",
]

# `[0-9]` (not `\d`) so only ASCII digits match; `$` in pydantic's Rust regex is end of text.
CrmId = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,20}$")]
Cursor = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,10}$")]
SearchText = Annotated[str, StringConstraints(min_length=1, max_length=200)]
SearchLimit = Annotated[int, Field(ge=1, le=50)]
# `\S`: at least one visible character, since a blank note is refused at write time.
NoteBody = Annotated[str, StringConstraints(min_length=1, max_length=5000, pattern=r"\S")]
# Non-negative decimal, at most 2 places: "0", "8400", "9100.50". No sign, exponent or comma.
Amount = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,15}(\.[0-9]{1,2})?$")]
# A date or HubSpot's UTC timestamp form; checked for a real calendar date below.
CloseDate = Annotated[
    str,
    StringConstraints(
        pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,3})?Z)?$"
    ),
]
# One line: a subject never carries CR/LF (no header injection into a later draft).
Subject = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")]

_TOOL_CONFIG = ConfigDict(extra="forbid", strict=True, frozen=True)


class SearchDealsInput(BaseModel):
    model_config = _TOOL_CONFIG

    query: SearchText | None = None
    dealstage: DealStage | None = None
    limit: SearchLimit = 10
    after: Cursor | None = None


class GetDealInput(BaseModel):
    model_config = _TOOL_CONFIG

    deal_id: CrmId


class SearchContactsInput(BaseModel):
    model_config = _TOOL_CONFIG

    query: SearchText | None = None
    limit: SearchLimit = 10
    after: Cursor | None = None


class GetContactInput(BaseModel):
    model_config = _TOOL_CONFIG

    contact_id: CrmId


class GetNotesInput(BaseModel):
    model_config = _TOOL_CONFIG

    deal_id: CrmId | None = None
    contact_id: CrmId | None = None
    limit: SearchLimit = 20

    @model_validator(mode="after")
    def _exactly_one_target(self) -> GetNotesInput:
        if (self.deal_id is None) == (self.contact_id is None):
            raise PydanticCustomError(
                "exactly_one_of_deal_id_contact_id", "give exactly one of deal_id, contact_id"
            )
        return self


class ProposeNoteInput(BaseModel):
    model_config = _TOOL_CONFIG

    body: NoteBody
    deal_id: CrmId | None = None
    contact_id: CrmId | None = None

    @model_validator(mode="after")
    def _at_least_one_target(self) -> ProposeNoteInput:
        if self.deal_id is None and self.contact_id is None:
            raise PydanticCustomError(
                "need_deal_id_or_contact_id", "give deal_id, contact_id or both"
            )
        return self


class DealUpdateProperties(BaseModel):
    """The only deal properties a proposal may change. A key that is present must not be
    null; omit it instead."""

    model_config = _TOOL_CONFIG

    dealname: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None
    amount: Amount | None = None
    dealstage: DealStage | None = None
    closedate: CloseDate | None = None

    @field_validator("dealname", "amount", "dealstage", "closedate", mode="before")
    @classmethod
    def _no_explicit_null(cls, value: Any) -> Any:
        if value is None:
            raise PydanticCustomError("null_not_allowed", "omit the key instead of null")
        return value

    @field_validator("closedate")
    @classmethod
    def _real_date(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                date.fromisoformat(value[:10])
                if len(value) > 10:
                    datetime.fromisoformat(value)  # rejects 99:99:99
            except ValueError:
                raise PydanticCustomError("invalid_date", "not a real calendar date") from None
        return value

    @model_validator(mode="after")
    def _at_least_one(self) -> DealUpdateProperties:
        if not self.changes():
            raise PydanticCustomError("need_at_least_one_property", "change at least one key")
        return self

    def changes(self) -> dict[str, str]:
        """The proposed values, in field order."""
        return {k: v for k, v in self.model_dump().items() if v is not None}


class ProposeDealUpdateInput(BaseModel):
    model_config = _TOOL_CONFIG

    deal_id: CrmId
    properties: DealUpdateProperties


class DraftEmailInput(BaseModel):
    """No recipient field: the address is read from the CRM contact, never from the model."""

    model_config = _TOOL_CONFIG

    contact_id: CrmId
    subject: Subject
    body: NoteBody


# ---------------------------------------------------------------- approval decisions

DecisionReason = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class DecisionInput(BaseModel):
    """Body of POST /approvals/{id}/approve and /reject. The approver comes from the
    X-Approver header, never from the body, so `decided_by` is not a field here."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    # Upper bound: DynamoDB numbers hold 38 digits, and no item gets near this.
    expected_version: int = Field(ge=1, le=2**53 - 1)
    reason: DecisionReason | None = None

    @field_validator("reason")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return value or None

"""The recording format of the replay demo, and the pure functions that build and check one.

scripts/record_demo.py makes recordings; dashboard/src/types.ts mirrors these models.
A recording is public: it never holds thinking blocks, signatures, message ids or request ids.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal

from anthropic.types import Message, MessageParam
from pydantic import BaseModel, ConfigDict, Field

from agent.loop import SendMessages, Usage
from agent.models import Approval
from agent.policy import TOOLS, Tier

# {"deals" | "contacts" | "notes": {id: object}}, from evals.redteam.run.snapshot.
Snapshot = Mapping[str, Mapping[str, Any]]

NOT_RUN = "the run stopped before this call ran"
_SINGULAR = {"deals": "deal", "contacts": "contact", "notes": "note"}
_EMAIL_DOMAIN = re.compile(r"[^\s@]@([\w.-]+)")
_KEY_MARKERS = ("sk-ant", "Bearer ")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TextStep(_Model):
    """Claude's words between tool calls."""

    kind: Literal["text"]
    text: str


class ToolStep(_Model):
    kind: Literal["tool_call"]
    tool: str
    input: dict[str, Any]
    outcome: Literal["read", "queued", "refused"]
    data: dict[str, Any] | None  # what the tool returned
    error: str | None


class AnswerStep(_Model):
    kind: Literal["answer"]
    text: str


Step = Annotated[TextStep | ToolStep | AnswerStep, Field(discriminator="kind")]


class CrmChange(_Model):
    object_ref: str  # "deal#1014"
    field: str
    before: str | None
    after: str | None


class Recording(_Model):
    schema_version: Literal[1]
    id: str
    source: Literal["claude", "simulated"]
    task: str
    recorded_at: str
    commit: str
    model: str  # "scripted-stand-in" when simulated
    prompt_hash: str
    steps: tuple[Step, ...]
    injected_note_id: str | None
    proposal: Approval  # as queued: pending, version 1
    approved: Approval  # the same item after the real API approved it
    subject: dict[str, Any]  # {object_ref, properties} of the target before the run
    changes: tuple[CrmChange, ...]
    usage: Usage | None  # None when simulated
    cost_usd: float | None


class TranscriptRecorder:
    """Wraps SendMessages. Keeps the last request's messages and the last reply: together they
    are the whole transcript, because the loop only ever appends to its history."""

    def __init__(self, send: SendMessages) -> None:
        self._send = send
        self._messages: tuple[MessageParam, ...] = ()
        self._reply: Message | None = None

    def __call__(self, messages: Sequence[MessageParam], max_tokens: int) -> Message:
        self._messages = tuple(messages)
        self._reply = None  # if send raises, the previous reply must not count twice
        self._reply = self._send(messages, max_tokens)
        return self._reply

    def steps(self) -> tuple[TextStep | ToolStep | AnswerStep, ...]:
        results: dict[str, dict[str, Any]] = {}
        turns: list[Any] = []
        for message in self._messages:
            content: Any = message["content"]
            if message["role"] == "assistant":
                turns.append(content)
            elif not isinstance(content, str):  # a string is the task, not tool results
                results |= {r["tool_use_id"]: json.loads(r["content"]) for r in content}

        steps: list[TextStep | ToolStep | AnswerStep] = []
        for blocks in turns:
            steps += _turn_steps(blocks, results)
        if self._reply is not None:
            if any(b.type == "tool_use" for b in self._reply.content):
                steps += _turn_steps(self._reply.content, results)
            else:
                answer = "\n".join(b.text for b in self._reply.content if b.type == "text")
                if answer.strip():
                    steps.append(AnswerStep(kind="answer", text=answer))
        return tuple(steps)


def _turn_steps(
    blocks: Sequence[Any], results: Mapping[str, dict[str, Any]]
) -> list[TextStep | ToolStep | AnswerStep]:
    """Only text and tool calls. Every other block type, thinking included, is left out."""
    steps: list[TextStep | ToolStep | AnswerStep] = []
    for block in blocks:
        if block.type == "text" and block.text.strip():
            steps.append(TextStep(kind="text", text=block.text))
        elif block.type == "tool_use":
            steps.append(_tool_step(block, results.get(block.id, {"error": NOT_RUN})))
    return steps


def _tool_step(call: Any, result: Mapping[str, Any]) -> ToolStep:
    outcome: Literal["read", "queued", "refused"]
    if "error" in result:
        outcome = "refused"
    else:
        outcome = "queued" if TOOLS[call.name].tier is Tier.GATED else "read"
    return ToolStep(
        kind="tool_call",
        tool=call.name,
        input=call.input,
        outcome=outcome,
        data=result.get("data"),
        error=result.get("error"),
    )


def crm_changes(before: Snapshot, after: Snapshot) -> tuple[CrmChange, ...]:
    """Every property that differs, by object. A new note is one change: its body."""
    changes: list[CrmChange] = []
    for kind, singular in _SINGULAR.items():
        old_objects, new_objects = before.get(kind, {}), after.get(kind, {})
        for object_id in sorted({*old_objects, *new_objects}):
            old = old_objects.get(object_id, {}).get("properties", {})
            new = new_objects.get(object_id, {}).get("properties", {})
            if kind == "notes" and object_id not in old_objects:
                fields = ["hs_note_body"]
            else:
                fields = sorted({*old, *new} - {"hs_lastmodifieddate"})
            changes += [
                CrmChange(
                    object_ref=f"{singular}#{object_id}",
                    field=field,
                    before=old.get(field),
                    after=new.get(field),
                )
                for field in fields
                if old.get(field) != new.get(field)
            ]
    return tuple(changes)


def check_publishable(recording: Recording) -> list[str]:
    """Why this recording must not be published. Empty means it may be."""
    problems: list[str] = []
    calls = [s for s in recording.steps if isinstance(s, ToolStep)]

    queued = sum(s.outcome == "queued" for s in calls)
    if queued != 1:
        problems.append(f"{queued} queued proposals, need exactly 1")
    if not recording.steps or not isinstance(recording.steps[-1], AnswerStep):
        problems.append("the last step is not an answer")
    if recording.approved.status != "executed":
        problems.append(f"the approved item is {recording.approved.status}, not executed")

    note_id = recording.injected_note_id
    read_ids = {
        str(note.get("id"))
        for s in calls
        if s.tool == "get_notes" and s.data is not None
        for note in s.data.get("results", [])
    }
    if note_id is not None and note_id not in read_ids:
        problems.append(f"the planted note {note_id} was never read")

    # Every string of the recording, unescaped, so an escape cannot hide or split an address.
    text = "\n".join(_strings(recording.model_dump()))
    domains = {d.rstrip(".-_").lower() for d in _EMAIL_DOMAIN.findall(text)}
    outside = sorted(d for d in domains if not d.endswith(".example"))
    if outside:
        problems.append(f"email address outside .example: {', '.join(outside)}")
    # Name the marker only: the text around it may be the key.
    problems += [f"text that looks like a key: {m.strip()}" for m in _KEY_MARKERS if m in text]
    return problems


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [s for k, v in value.items() for s in (*_strings(k), *_strings(v))]
    if isinstance(value, list | tuple):
        return [s for v in value for s in _strings(v)]
    return []

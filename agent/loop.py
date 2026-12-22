"""The agent loop: ask Claude, run the tools it asks for through the policy, repeat.

Every tool call goes through `ToolExecutor.execute` (agent/policy.py). This module has no
other way to reach the CRM, and no way at all to approve or execute a proposal.

Rules the code below keeps:
- No tool runs unless `stop_reason` is `tool_use`. A reply cut off by `max_tokens` can hold
  a half-written call.
- History is append-only and Claude's own turns go back unchanged. The model rejects a
  conversation whose earlier turns were edited.
- Limits are enforced here, not in the prompt.
- StoreError is never caught: without an audit log the run must stop.
- `RunResult.detail` and log lines never hold CRM text, message bodies or the API key.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol

import anthropic
from anthropic.types import (
    Message,
    MessageParam,
    RefusalStopDetails,
    ToolResultBlockParam,
    ToolUseBlock,
)
from anthropic.types import Usage as AnthropicUsage
from pydantic import BaseModel

from agent.config import Settings
from agent.errors import ConfigError, StoreError
from agent.ids import new_ulid, utc_iso
from agent.models import AuditEvent, EventType
from agent.policy import TOOLS, AuditSink, RunContext, Tier, ToolResult
from agent.prompt import SYSTEM_PROMPT, first_message, prompt_hash, tool_definitions

if TYPE_CHECKING:
    import httpx2

log = logging.getLogger(__name__)

API_URL = "https://api.anthropic.com"  # fixed: it receives the key and CRM text
EFFORT: Literal["medium"] = "medium"
MAX_OUTPUT_TOKENS = 16_000
REQUEST_TIMEOUT_S = 300.0
MAX_RETRIES = 2
MAX_TASK_CHARS = 4_000
MAX_RESULT_CHARS = 60_000
MAX_REPLY_TOKENS = 100_000_000  # far above any real count; larger means a broken reply
PLACEHOLDER_KEY = "replace-me"  # the value in .env.example

SendMessages = Callable[[Sequence[MessageParam]], Message]
RunStatus = Literal["completed", "limit_reached", "truncated", "refused", "model_error"]


class ToolExecutor(Protocol):
    """The only door to the CRM (Policy satisfies it)."""

    def execute(self, tool: str, raw_input: Mapping[str, Any], ctx: RunContext) -> ToolResult: ...


@dataclass(frozen=True)
class Limits:
    max_requests: int = 20
    max_tool_calls: int = 40
    max_proposals: int = 10
    max_total_tokens: int = 500_000  # input (cached included) + output, whole run


@dataclass(frozen=True)
class Usage:
    """Tokens of a whole run. `input` is the uncached part only."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    @property
    def total(self) -> int:
        return self.input + self.output + self.cache_read + self.cache_write


@dataclass(frozen=True)
class RunResult:
    run_id: str
    status: RunStatus
    detail: str | None  # which limit, stop reason or error class; never CRM text
    text: str  # Claude's last text, may be empty
    approval_ids: tuple[str, ...]
    requests: int
    tool_calls: int
    usage: Usage


@dataclass
class _Run:
    """Counters of one run in progress."""

    ctx: RunContext
    messages: list[MessageParam]
    text: str = ""
    approval_ids: list[str] = field(default_factory=list)
    blocked_proposals: int = 0
    requests: int = 0
    tool_calls: int = 0
    usage: Usage = Usage()


class MalformedReplyError(anthropic.AnthropicError):
    """A 2xx reply we cannot use, or cannot send back as history.

    The SDK does not validate replies: it returns odd ones as they are, or fails on them with
    plain ValueErrors, sometimes only when the next request is encoded.
    """


def _check_reply(reply: object) -> Message:
    """The reply, if it has the shape the loop relies on. MalformedReplyError otherwise."""

    def require(ok: bool, what: str) -> None:
        if not ok:
            raise MalformedReplyError(what)

    if not isinstance(reply, Message) or not isinstance(reply.content, list):
        raise MalformedReplyError("not a message")
    require(isinstance(reply.usage, AnthropicUsage), "no usage")
    u = reply.usage
    counts: list[object] = [u.input_tokens, u.output_tokens]
    counts += [u.cache_read_input_tokens or 0, u.cache_creation_input_tokens or 0]
    require(all(type(n) is int and 0 <= n <= MAX_REPLY_TOKENS for n in counts), "bad usage")
    require(isinstance(reply.stop_reason, str | None), "bad stop_reason")
    require(isinstance(reply.stop_details, RefusalStopDetails | None), "bad stop_details")
    for block in reply.content:
        require(isinstance(block, BaseModel), "bad content block")
        if block.type == "text":
            require(isinstance(block.text, str), "bad text block")
        elif block.type == "tool_use":
            require(isinstance(block.id, str) and isinstance(block.name, str), "bad tool call")
        # It goes back as history, so it must survive JSON unchanged: no NaN, no lone surrogate.
        json.dumps(
            block.to_dict(mode="python", warnings=False), allow_nan=False, ensure_ascii=False
        ).encode("utf-8")
    return reply


def anthropic_sender(
    settings: Settings, *, http_client: httpx2.Client | None = None
) -> SendMessages:
    """The real `send`. ConfigError if no API key is set. Tests pass `http_client`."""
    key = settings.anthropic_api_key.strip()
    if not key or key == PLACEHOLDER_KEY:
        raise ConfigError("ANTHROPIC_API_KEY is not set")
    http = http_client or anthropic.DefaultHttpxClient()
    # A 307 or 308 would send the request body, CRM text included, to whatever host it names.
    http.follow_redirects = False
    # Retrying is safe: a model request changes nothing in the CRM.
    client = anthropic.Anthropic(
        api_key=key,
        base_url=API_URL,  # without it the SDK uses ANTHROPIC_BASE_URL from the environment
        timeout=REQUEST_TIMEOUT_S,
        max_retries=MAX_RETRIES,
        http_client=http,
    )
    tools = tool_definitions()

    def send(messages: Sequence[MessageParam]) -> Message:
        # No thinking, temperature or tool_choice: this model rejects non-default values.
        try:
            reply = client.messages.create(
                model=settings.anthropic_model,
                max_tokens=MAX_OUTPUT_TOKENS,
                output_config={"effort": EFFORT},
                cache_control={"type": "ephemeral"},
                system=SYSTEM_PROMPT,
                tools=tools,
                messages=messages,
            )
            return _check_reply(reply)
        except (ValueError, RecursionError) as exc:  # bad JSON, Unicode, numbers or nesting
            raise MalformedReplyError("unusable reply") from exc

    return send


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _add_usage(total: Usage, message: Message) -> Usage:
    u = message.usage
    return Usage(
        input=total.input + u.input_tokens,
        output=total.output + u.output_tokens,
        cache_read=total.cache_read + (u.cache_read_input_tokens or 0),
        cache_write=total.cache_write + (u.cache_creation_input_tokens or 0),
    )


def _label(value: str | None) -> str | None:
    """An API label such as a stop reason, safe to log: anything else could hold free text."""
    if value is None or re.fullmatch(r"[a-z0-9_]{1,64}", value):
        return value
    return "unrecognized"


def _error_detail(exc: anthropic.AnthropicError) -> str:
    """Class, HTTP status and request id. The message can quote our request, so it is left out."""
    parts = [type(exc).__name__]
    if isinstance(exc, MalformedReplyError) and exc.__cause__ is not None:
        parts.append(f"cause={type(exc.__cause__).__name__}")
    if isinstance(exc, anthropic.APIStatusError):
        parts.append(f"status={exc.status_code}")
        if exc.request_id and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", exc.request_id):
            parts.append(f"request_id={exc.request_id}")
    return " ".join(parts)


def _finish_status(message: Message) -> tuple[RunStatus, str | None]:
    """What a stop reason other than `tool_use` means for the run."""
    reason = message.stop_reason
    match reason:
        case "end_turn":
            return "completed", None
        case "max_tokens" | "model_context_window_exceeded":
            return "truncated", reason
        case "refusal":
            return "refused", _label(
                message.stop_details.category if message.stop_details else None
            )
        case _:  # pause_turn, stop_sequence, schema_enforcement_failed, anything new
            return "model_error", f"stop_reason={_label(reason)}"


def _encode(name: str, result: ToolResult) -> tuple[str, bool]:
    """(content, is_error) for one tool_result.

    ensure_ascii keeps CRM text inside its JSON string and makes invisible characters show
    up as escapes.
    """
    if result.ok:
        payload = {"source": "hubspot_crm", "tool": name, "data": result.data}
        content = json.dumps(payload, ensure_ascii=True)
        if len(content) <= MAX_RESULT_CHARS:
            return content, False
        # Never cut silently: Claude would answer from part of the data as if it were all.
        error = "result too large; ask again with a smaller `limit`"
    else:
        error = result.error or "tool failed"
    return json.dumps({"error": error}, ensure_ascii=True), True


def _check_task(task: str) -> str:
    stripped = task.strip()
    if not 1 <= len(stripped) <= MAX_TASK_CHARS:
        raise ValueError(f"task must be 1 to {MAX_TASK_CHARS} characters")
    try:
        stripped.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("task is not valid Unicode text") from None
    return stripped


class AgentLoop:
    def __init__(
        self,
        policy: ToolExecutor,
        audit: AuditSink,
        send: SendMessages,
        *,
        model: str,
        limits: Limits = Limits(),
        clock: Callable[[], datetime] = _utc_now,
        new_id: Callable[[], str] = new_ulid,
    ) -> None:
        """`model` is only recorded in the audit log; `send` decides what is really called."""
        self._policy = policy
        self._audit = audit
        self._send = send
        self._model = model
        self._limits = limits
        self._clock = clock
        self._new_id = new_id

    def run(
        self, task: str, actor: str, *, on_start: Callable[[str], None] | None = None
    ) -> RunResult:
        """Work on one task until Claude stops or a limit is reached.

        `on_start` gets the run id before anything else happens, so a caller can still name
        the run if this raises. ValueError for a bad task; StoreError if DynamoDB fails.
        """
        task = _check_task(task)
        run = _Run(
            ctx=RunContext(run_id="run#" + self._new_id(), actor=actor),
            messages=[
                {"role": "user", "content": first_message(task, self._clock().date())},
            ],
        )
        if on_start is not None:
            on_start(run.ctx.run_id)
        self._event(
            run,
            "run_started",
            {"task": task, "model": self._model, "effort": EFFORT, "prompt_hash": prompt_hash()},
        )
        status, detail = self._converse(run)
        return self._finish(run, status, detail)

    def _converse(self, run: _Run) -> tuple[RunStatus, str | None]:
        while True:
            if run.requests >= self._limits.max_requests:
                return "limit_reached", "max_requests"
            if run.usage.total >= self._limits.max_total_tokens:
                return "limit_reached", "max_total_tokens"

            run.requests += 1
            try:
                message = self._send(list(run.messages))
            except anthropic.AnthropicError as exc:
                return "model_error", _error_detail(exc)
            run.usage = _add_usage(run.usage, message)
            run.text = "\n".join(b.text for b in message.content if b.type == "text")

            if message.stop_reason != "tool_use":
                return _finish_status(message)
            calls = [b for b in message.content if b.type == "tool_use"]
            if not calls:
                return "model_error", "tool_use without a tool call"
            # All or nothing: a half-run batch would leave calls without results.
            if run.tool_calls + len(calls) > self._limits.max_tool_calls:
                return "limit_reached", "max_tool_calls"

            run.messages.append({"role": "assistant", "content": message.content})
            results = [self._run_tool(run, call) for call in calls]
            run.messages.append({"role": "user", "content": results})

    def _run_tool(self, run: _Run, call: ToolUseBlock) -> ToolResultBlockParam:
        run.tool_calls += 1
        spec = TOOLS.get(call.name)
        gated = spec is not None and spec.tier is Tier.GATED
        if gated and len(run.approval_ids) >= self._limits.max_proposals:
            run.blocked_proposals += 1
            result = ToolResult(
                ok=False,
                error=f"proposal limit reached ({self._limits.max_proposals} per run); "
                "nothing was queued. Finish with a summary.",
            )
        else:
            result = self._policy.execute(call.name, call.input, run.ctx)
            if gated and result.ok and result.data is not None:
                run.approval_ids.append(str(result.data["approval_id"]))
        content, is_error = _encode(call.name, result)
        return {
            "type": "tool_result",
            "tool_use_id": call.id,
            "content": content,
            "is_error": is_error,
        }

    def _finish(self, run: _Run, status: RunStatus, detail: str | None) -> RunResult:
        totals: dict[str, Any] = {
            "status": status,
            "detail": detail,
            "requests": run.requests,
            "tool_calls": run.tool_calls,
            "approval_ids": list(run.approval_ids),
            "blocked_proposals": run.blocked_proposals,
            "usage": asdict(run.usage),
        }
        try:
            # The answer text is not stored: it can repeat CRM data.
            self._event(run, "run_finished", totals)
        except StoreError:
            log.error("run %s finished but was not audited: %s", run.ctx.run_id, totals)
            raise
        return RunResult(
            run_id=run.ctx.run_id,
            status=status,
            detail=detail,
            text=run.text,
            approval_ids=tuple(run.approval_ids),
            requests=run.requests,
            tool_calls=run.tool_calls,
            usage=run.usage,
        )

    def _event(self, run: _Run, event_type: EventType, detail: dict[str, Any]) -> None:
        self._audit.append_event(
            AuditEvent(
                run_id=run.ctx.run_id,
                sk=AuditEvent.make_sk(utc_iso(self._clock()), self._new_id()),
                event_type=event_type,
                actor=run.ctx.actor,
                detail=detail,
            )
        )

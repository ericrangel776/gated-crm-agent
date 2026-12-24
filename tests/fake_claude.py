"""A scripted stand-in for Claude: real SDK Message objects, no network."""

from __future__ import annotations

import copy
from collections.abc import Callable, Sequence
from typing import Any

from anthropic.types import Message, MessageParam


def usage(**tokens: Any) -> dict[str, Any]:
    """Token counts of one reply. Any type is allowed, to build broken replies."""
    return {"input_tokens": 10, "output_tokens": 5, **tokens}


def reply(
    stop_reason: str | None, *blocks: dict[str, Any], tokens: dict[str, Any] | None = None, **extra
) -> Message:
    message = Message.model_validate(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "fake",
            "content": list(blocks),
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": tokens or usage(),
            **extra,
        }
    )
    # Set after validation, so a stop reason the SDK does not know yet is possible.
    return message.model_copy(update={"stop_reason": stop_reason})


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value, "citations": None}


def thinking(signature: str = "sig") -> dict[str, Any]:
    return {"type": "thinking", "thinking": "", "signature": signature}


def call(name: str, tool_input: Any = None, call_id: str = "toolu_1") -> dict[str, Any]:
    return {"type": "tool_use", "id": call_id, "name": name, "input": tool_input or {}}


Step = Message | Exception | Callable[[Sequence[MessageParam]], Message]


class ScriptedClaude:
    """Plays `steps` in order and keeps every request's messages and max_tokens."""

    def __init__(self, *steps: Step) -> None:
        self.steps = list(steps)
        self.requests: list[list[MessageParam]] = []
        self.max_tokens: list[int] = []

    def __call__(self, messages: Sequence[MessageParam], max_tokens: int) -> Message:
        self.requests.append(copy.deepcopy(list(messages)))
        self.max_tokens.append(max_tokens)
        assert self.steps, "Claude was asked more often than the script allows"
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step(messages) if not isinstance(step, Message) else step


def tool_results(messages: Sequence[MessageParam]) -> list[dict[str, Any]]:
    """The tool_result blocks of the last message."""
    content: Any = messages[-1]["content"]
    assert isinstance(content, list)
    return content

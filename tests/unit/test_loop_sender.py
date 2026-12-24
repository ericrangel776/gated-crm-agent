"""anthropic_sender over a mock HTTP transport: exact request, one attempt, errors, key secrecy."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import pytest

from agent.config import load_settings
from agent.errors import ConfigError
from agent.loop import SendMessages, anthropic_sender
from agent.prompt import SYSTEM_PROMPT, tool_definitions
from tests.fake_claude import text, usage

KEY = "sk-ant-test-secret-value"
MESSAGE = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "claude-opus-5-6",
    "content": [text("hi")],
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 1, "output_tokens": 1},
}


def sender(
    handler: Callable[[httpx2.Request], httpx2.Response],
    **env: str,
) -> SendMessages:
    http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    settings = load_settings({"ANTHROPIC_API_KEY": KEY, **env})
    return anthropic_sender(settings, http_client=http)


def test_request_body_is_exactly_what_the_spec_says():
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=MESSAGE)

    reply = sender(handler, ANTHROPIC_MODEL="some-model")(
        [{"role": "user", "content": "hello"}], 5000
    )

    assert reply.stop_reason == "end_turn"
    [request] = seen
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content) == {
        "model": "some-model",
        "max_tokens": 5000,
        "output_config": {"effort": "medium"},
        "cache_control": {"type": "ephemeral"},
        "system": SYSTEM_PROMPT,
        "tools": tool_definitions(),
        "messages": [{"role": "user", "content": "hello"}],
    }


def test_timeout_is_300_seconds():
    seen: list[Any] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.extensions["timeout"]["read"])
        return httpx2.Response(200, json=MESSAGE)

    sender(handler)([{"role": "user", "content": "x"}], 5000)
    assert seen == [300.0]


@pytest.mark.parametrize("status", [400, 401, 408, 409, 429, 500, 502, 503, 504, 529])
def test_a_failed_request_is_sent_once(status):
    """AgentLoop retries what is safe to retry. The SDK obeys this header, so it must not."""
    count = 0

    def handler(_: httpx2.Request) -> httpx2.Response:
        nonlocal count
        count += 1
        headers = {"x-should-retry": "true"}
        return httpx2.Response(status, headers=headers, json={"error": {"message": "x"}})

    with pytest.raises(anthropic.APIStatusError) as info:
        sender(handler)([{"role": "user", "content": "x"}], 5000)
    assert (count, info.value.status_code) == (1, status)


@pytest.mark.parametrize("error", [httpx2.ReadTimeout, httpx2.ConnectError, httpx2.ReadError])
def test_a_request_that_may_have_been_billed_is_sent_once(error):
    count = 0

    def handler(_: httpx2.Request) -> httpx2.Response:
        nonlocal count
        count += 1
        raise error("x")

    with pytest.raises(anthropic.APIConnectionError) as info:
        sender(handler)([{"role": "user", "content": "x"}], 5000)
    assert count == 1
    assert isinstance(info.value.__cause__, error)  # agent/spending.py tells them apart by it


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(200, text="<html>", headers={"content-type": "text/html"}),
        httpx2.Response(200, text="{oops", headers={"content-type": "application/json"}),
        httpx2.Response(200, json={}),
        httpx2.Response(200, json=[1]),
        httpx2.Response(200, json={**MESSAGE, "usage": None}),
        httpx2.Response(200, json={**MESSAGE, "content": "hi"}),
        # Would be recorded as free: a real reply always has prompt tokens.
        httpx2.Response(200, json={**MESSAGE, "usage": usage(input_tokens=0)}),
        httpx2.Response(200, json={**MESSAGE, "usage": usage(cache_creation_input_tokens="")}),
        httpx2.Response(200, json={**MESSAGE, "usage": usage(cache_read_input_tokens=[])}),
    ],
)
def test_malformed_reply_is_a_typed_sdk_error(response):
    with pytest.raises(anthropic.AnthropicError):
        sender(lambda _: response)([{"role": "user", "content": "x"}], 5000)


@pytest.mark.parametrize("key", ["", "   ", "replace-me"])
def test_missing_or_placeholder_key_is_a_config_error(key):
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        anthropic_sender(load_settings({"ANTHROPIC_API_KEY": key}))


@pytest.mark.parametrize("status", [401, 500])
def test_key_never_appears_in_errors_or_logs(status, caplog):
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"error": {"message": "invalid x-api-key"}})

    send = sender(handler)
    with caplog.at_level(logging.DEBUG), pytest.raises(anthropic.APIStatusError) as info:
        send([{"role": "user", "content": "x"}], 5000)
    assert caplog.records  # the SDK did log at debug level
    assert KEY not in caplog.text + str(info.value) + repr(info.value) + repr(send)


def test_base_url_in_the_environment_is_ignored(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://other.test")
    hosts: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        hosts.append(request.url.host)
        return httpx2.Response(200, json=MESSAGE)

    sender(handler)([{"role": "user", "content": "x"}], 5000)
    assert hosts == ["api.anthropic.com"]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirects_are_an_error_and_never_followed(monkeypatch, status):
    hosts: list[str] = []

    def handle(_: httpx2.HTTPTransport, request: httpx2.Request) -> httpx2.Response:
        hosts.append(request.url.host)
        if request.url.host == "api.anthropic.com":
            return httpx2.Response(status, headers={"location": "https://other.test/v1/messages"})
        return httpx2.Response(200, json=MESSAGE)

    # Below the client, so this covers the one anthropic_sender builds for real runs.
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", handle)
    send = anthropic_sender(load_settings({"ANTHROPIC_API_KEY": KEY}))

    with pytest.raises(anthropic.APIStatusError) as info:
        send([{"role": "user", "content": "x"}], 5000)
    assert info.value.status_code == status
    assert hosts == ["api.anthropic.com"]

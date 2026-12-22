"""anthropic_sender over a mock HTTP transport: exact request, retries, errors, key secrecy."""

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
from tests.fake_claude import text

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


@pytest.fixture(autouse=True)
def no_retry_wait(monkeypatch):
    monkeypatch.setattr("anthropic._base_client.time.sleep", lambda _: None)


def sender(handler: Callable[[httpx2.Request], httpx2.Response], **env: str) -> SendMessages:
    http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    return anthropic_sender(load_settings({"ANTHROPIC_API_KEY": KEY, **env}), http_client=http)


def test_request_body_is_exactly_what_the_spec_says():
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=MESSAGE)

    reply = sender(handler, ANTHROPIC_MODEL="some-model")([{"role": "user", "content": "hello"}])

    assert reply.stop_reason == "end_turn"
    [request] = seen
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(request.content) == {
        "model": "some-model",
        "max_tokens": 16000,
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

    sender(handler)([{"role": "user", "content": "x"}])
    assert seen == [300.0]


def test_server_errors_are_retried_twice_then_raised():
    count = 0

    def handler(_: httpx2.Request) -> httpx2.Response:
        nonlocal count
        count += 1
        return httpx2.Response(500, json={"error": {"message": "x"}})

    with pytest.raises(anthropic.InternalServerError):
        sender(handler)([{"role": "user", "content": "x"}])
    assert count == 3


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(200, text="<html>", headers={"content-type": "text/html"}),
        httpx2.Response(200, text="{oops", headers={"content-type": "application/json"}),
        httpx2.Response(200, json={}),
        httpx2.Response(200, json=[1]),
        httpx2.Response(200, json={**MESSAGE, "usage": None}),
        httpx2.Response(200, json={**MESSAGE, "content": "hi"}),
    ],
)
def test_malformed_reply_is_a_typed_sdk_error(response):
    with pytest.raises(anthropic.AnthropicError):
        sender(lambda _: response)([{"role": "user", "content": "x"}])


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
        send([{"role": "user", "content": "x"}])
    assert caplog.records  # the SDK did log at debug level
    assert KEY not in caplog.text + str(info.value) + repr(info.value) + repr(send)


def test_base_url_in_the_environment_is_ignored(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://other.test")
    hosts: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        hosts.append(request.url.host)
        return httpx2.Response(200, json=MESSAGE)

    sender(handler)([{"role": "user", "content": "x"}])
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
        send([{"role": "user", "content": "x"}])
    assert info.value.status_code == status
    assert hosts == ["api.anthropic.com"]

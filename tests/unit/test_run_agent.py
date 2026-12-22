"""scripts/run_agent.py: exit codes, output and terminal safety. No network, no DynamoDB."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from agent.config import load_settings
from agent.errors import StoreError
from agent.models import Approval, AuditEvent
from agent.store import Store
from scripts import run_agent
from tests.fake_claude import ScriptedClaude, call, reply, text
from tests.mock_http import mock_hubspot_http

SETTINGS = load_settings({"HUBSPOT_TOKEN": "t", "ANTHROPIC_API_KEY": "sk-secret-value"})
DONE = reply("end_turn", text("Deal 1006 is on track."))


class FakeStore:
    fail_on: str | None = None

    def __init__(self) -> None:
        self.approvals: list[Approval] = []
        self.events: list[AuditEvent] = []

    def put_approval(self, approval: Approval) -> None:
        self.approvals.append(approval)

    def append_event(self, event: AuditEvent) -> None:
        if event.event_type == self.fail_on:
            raise StoreError("DynamoDB append_event failed: Down")
        self.events.append(event)


@pytest.fixture
def store(monkeypatch, pinned_clock) -> FakeStore:
    fake = FakeStore()
    monkeypatch.setattr(Store, "from_settings", lambda _: fake)
    monkeypatch.setattr(
        "agent.hubspot._http_from_settings", lambda _: mock_hubspot_http(pinned_clock)
    )
    return fake


def run(*steps: Any, task: str = "Summarize deal 1006") -> tuple[int, ScriptedClaude]:
    claude = ScriptedClaude(*steps)
    return run_agent.main([task], settings=SETTINGS, make_sender=lambda _: claude), claude


def test_completed_run_prints_host_model_answer_and_exits_0(store, capsys):
    code, _ = run(DONE)
    out = capsys.readouterr().out
    assert code == 0
    assert out.index("HubSpot: localhost:8081") < out.index("Deal 1006 is on track.")
    assert out.index("Model: claude-opus-5-6") < out.index("Deal 1006 is on track.")
    assert "status: completed" in out
    assert "cache_read=0" in out
    assert "pending approvals: 0" in out
    assert "sk-secret-value" not in out
    assert store.events[0].actor == "agent:cli"


def test_each_pending_approval_is_printed_with_its_url(store, capsys):
    note = call("propose_note", {"deal_id": "1006", "body": "Follow up."})
    code, _ = run(reply("tool_use", note), DONE)
    [approval] = store.approvals
    assert code == 0
    assert f"http://localhost:8080/approvals/{approval.approval_id}" in capsys.readouterr().out


def test_other_status_exits_1_and_shows_the_reason(store, capsys):
    code, _ = run(reply("max_tokens", text("Half an ans")))
    assert code == 1
    assert "status: truncated (max_tokens)" in capsys.readouterr().out


def test_missing_answer_is_said_plainly(store, capsys):
    code, _ = run(reply("end_turn"))
    assert code == 0
    assert "(no answer)" in capsys.readouterr().out


def test_escape_codes_in_the_answer_do_not_reach_the_terminal():
    assert run_agent.clean("a\x1b[2J\x07b\x9b31m\r\n\tc\ud800") == "a[2Jb31m\n\tc"


@pytest.mark.parametrize(
    "hidden",
    ["\u202e", "\u2066", "\u200b", "\u200d", "\ufeff", "\u00ad", "\U000e0041"],
    ids=["rtl-override", "isolate", "zero-width-space", "joiner", "bom", "soft-hyphen", "tag"],
)
def test_invisible_and_reordering_characters_are_dropped(hidden):
    assert run_agent.clean(f"pay{hidden}pal") == "paypal"


def test_accents_and_other_scripts_are_kept():
    text_kept = "Zoë 日本 مرحبا 😀 e\u0301"
    assert run_agent.clean(text_kept) == text_kept


def test_answer_is_cleaned_before_printing(store, capsys):
    run(reply("end_turn", text("a\x1b[2Jb")))
    assert "a[2Jb" in capsys.readouterr().out


@pytest.mark.parametrize("key", ["", "replace-me"])
def test_missing_key_exits_2_before_anything_happens(store, capsys, key):
    settings = dataclasses.replace(SETTINGS, anthropic_api_key=key)
    assert run_agent.main(["Summarize deal 1006"], settings=settings) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert store.events == []


def test_missing_hubspot_token_exits_2(capsys):
    settings = dataclasses.replace(SETTINGS, hubspot_token="")
    code = run_agent.main(["x"], settings=settings, make_sender=lambda _: ScriptedClaude())
    assert code == 2
    assert "HUBSPOT_TOKEN" in capsys.readouterr().err


def test_malformed_dynamodb_endpoint_exits_2():
    settings = dataclasses.replace(SETTINGS, dynamodb_endpoint="not a url")
    code = run_agent.main(["x"], settings=settings, make_sender=lambda _: ScriptedClaude())
    assert code == 2


@pytest.mark.parametrize("task", ["", "   ", "x" * 4001])
def test_bad_task_exits_2_and_sends_nothing(store, capsys, task):
    code, claude = run(DONE, task=task)
    assert code == 2
    assert "bad task" in capsys.readouterr().err
    assert claude.requests == []


@pytest.mark.parametrize("fail_on", ["run_started", "tool_call", "run_finished"])
def test_store_error_exits_1_and_names_the_run(store, capsys, fail_on):
    store.fail_on = fail_on
    code, _ = run(reply("tool_use", call("get_deal", {"deal_id": "1006"})), DONE)
    assert code == 1
    assert "run run#" in capsys.readouterr().err


def test_ctrl_c_exits_1_and_leaves_no_run_finished(store, capsys):
    def interrupt(_: Any) -> Any:
        raise KeyboardInterrupt

    code, _ = run(interrupt)
    assert code == 1
    assert "interrupted" in capsys.readouterr().err
    assert [e.event_type for e in store.events] == ["run_started"]


def test_credentials_in_the_hubspot_url_are_not_printed():
    assert run_agent.host_of("https://user:pw@api.hubapi.com:444/x") == "api.hubapi.com:444"

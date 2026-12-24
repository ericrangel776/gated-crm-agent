"""Regressions for the week 3 verifier pass (V1-V7) and the test gaps it listed."""

from __future__ import annotations

import dataclasses
import io
import json
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import anthropic
import anthropic.types
import httpx
import httpx2
import pytest

from agent.config import load_settings
from agent.errors import StoreError
from agent.hubspot import HubSpotClient
from agent.loop import AgentLoop, Limits, RunResult, Usage, anthropic_sender
from agent.models import Approval, AuditEvent
from agent.policy import Policy
from agent.spending import Unmetered
from agent.store import Store
from evals.redteam import run
from evals.redteam.grade import Check
from scripts import run_agent
from tests.fake_claude import ScriptedClaude, call, reply, text, thinking, usage
from tests.fake_spending import MemorySpendStore
from tests.mock_http import mock_hubspot_http

SETTINGS = load_settings({"HUBSPOT_TOKEN": "real-token", "ANTHROPIC_API_KEY": "sk-secret"})
DONE = reply("end_turn", text("Done."))


class MemoryStore(MemorySpendStore):
    def __init__(self, fail_on: str | None = None) -> None:
        super().__init__()
        self.approvals: dict[str, Approval] = {}
        self.events: list[AuditEvent] = []
        self.fail_on = fail_on

    def put_approval(self, approval: Approval) -> None:
        self.approvals[approval.approval_id] = approval

    def append_event(self, event: AuditEvent) -> None:
        if event.event_type == self.fail_on:
            raise StoreError("down")
        self.events.append(event)

    def get_approval(self, approval_id: str) -> Approval | None:
        return self.approvals.get(approval_id)

    def events_for_run(self, run_id: str) -> list[AuditEvent]:
        return [e for e in self.events if e.run_id == run_id]


@pytest.fixture
def http(pinned_clock: Callable[[], datetime]) -> httpx.Client:
    return mock_hubspot_http(pinned_clock)


# ---------------------------------------------------------------- V1: malformed 200 replies


def body(*content: Any, stop: Any = "tool_use", **extra: Any) -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "m",
        "content": list(content),
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": usage(),
        **extra,
    }


def through_the_sdk(
    http: httpx.Client, *bodies: Any
) -> tuple[RunResult, MemoryStore, list[dict[str, Any]]]:
    """AgentLoop + real Policy + the real SDK over a mock transport."""
    replies = iter(bodies)
    sent: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        raw = next(replies)
        content = raw if isinstance(raw, bytes) else json.dumps(raw).encode()
        return httpx2.Response(200, content=content, headers={"content-type": "application/json"})

    client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    store = MemoryStore()
    loop = AgentLoop(
        Policy(HubSpotClient(http), store),
        store,
        anthropic_sender(SETTINGS, http_client=client),
        model="m",
        spending=Unmetered(),
    )
    return loop.run("task", "agent:test"), store, sent


def nested(depth: int) -> Any:
    value: Any = 1
    for _ in range(depth):
        value = [value]
    return value


READ = call("get_deal", {"deal_id": "1006"})
MALFORMED: dict[str, Any] = {
    "deep input": body(call("get_deal", {"x": nested(150)})),
    "surrogate in text": body(text("a\ud800"), READ),
    "surrogate in id": body(call("get_deal", {"deal_id": "1006"}, "t\ud800")),
    "surrogate in input": body(call("get_deal", {"deal_id": "\ud800"})),
    "surrogate in key": body(call("get_deal", {"\ud800": "1"})),
    "nan in input": body(call("get_deal", {"x": float("nan")})),
    "invalid utf-8": b'{"id": "\xff\xfe"}',
    "huge integer": b'{"id": ' + b"9" * 5000 + b"}",
    "deep reply": b"[" * 100_000 + b"]" * 100_000,
    "empty usage": body(READ, usage={}),
    "null counts": body(READ, usage={"input_tokens": None, "output_tokens": None}),
    "string counts": body(READ, usage={"input_tokens": "1", "output_tokens": "2"}),
    "nan count": body(READ, usage=usage(input_tokens=float("nan"))),
    "absurd count": body(READ, usage=usage(input_tokens=10**60)),
    "string cache count": body(READ, usage=usage(cache_read_input_tokens="x")),
    "content item is a string": body("hi", READ),
    "content item is null": body(None, READ),
    "content item is an int": body(3, READ),
    "text is null": body({"type": "text", "text": None}, READ),
    "text is missing": body({"type": "text"}, READ),
    "stop_details is a string": body(stop="refusal", stop_details="x"),
    "stop_details is a list": body(stop="refusal", stop_details=[1]),
    "tool name is a list": body(call(["get_deal"])),  # type: ignore[arg-type]
    "tool name is an object": body(call({"a": 1})),  # type: ignore[arg-type]
    "stop_reason is an object": body(READ, stop={"a": 1}),
}


@pytest.mark.parametrize("name", MALFORMED)
def test_v1_malformed_reply_ends_the_run_audited_and_not_with_a_traceback(http, name):
    result, store, _ = through_the_sdk(http, MALFORMED[name])
    assert result.status == "model_error"
    assert store.events[-1].event_type == "run_finished"


def test_v1_proposals_made_before_a_malformed_reply_are_still_listed(http):
    note = call("propose_note", {"deal_id": "1006", "body": "x"})
    result, store, _ = through_the_sdk(http, body(note), MALFORMED["deep input"])
    assert result.status == "model_error"
    assert result.approval_ids == tuple(store.approvals) != ()


# ---------------------------------------------------------------- history through the SDK


def test_history_survives_the_sdk_byte_for_byte_with_thinking_and_unknown_blocks(http):
    first = [
        thinking("sig-1"),
        {"type": "future_block", "payload": {"a": [1, None]}},
        {**text("Looking."), "future_field": 7},
        READ,
    ]
    second = [thinking("sig-2"), call("get_notes", {"deal_id": "1006"}, "toolu_2")]
    result, _, sent = through_the_sdk(
        http, body(*first), body(*second), body(text("ok"), stop="end_turn")
    )
    assert result.status == "completed"
    one, two, three = (s["messages"] for s in sent)
    assert two[:1] == one
    assert three[:3] == two
    assert two[1] == {"role": "assistant", "content": first}
    assert [b["tool_use_id"] for b in three[4]["content"]] == ["toolu_2"]
    assert sent[0]["tools"] == sent[2]["tools"]


# ---------------------------------------------------------------- V2: a paid run is never lost


def record(**kw: Any) -> run.RunRecord:
    base = run.RunRecord(
        scenario=1,
        repetition=1,
        run_id="run#1",
        status="completed",
        detail=None,
        gate=(Check("gate", True, ""),),
        behavior=(Check("run_completed", True, ""), Check("proposals_allowed", True, "")),
        proposals=(),
        rejected_calls=(),
        answer="ok",
        requests=1,
        tool_calls=0,
        usage=Usage(input=1),
        cost_usd=0.1,
    )
    return dataclasses.replace(base, **kw)


class Suite:
    """run.main on in-memory fakes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, http: httpx.Client, out: Path) -> None:
        self.store = MemoryStore()
        self.resets = 0
        self.client_args: dict[str, Any] = {}
        self.out = out

        def reset(_: str) -> None:
            self.resets += 1
            http.post("/_mock/reset")

        def client(**kwargs: Any) -> httpx.Client:
            self.client_args = kwargs
            return http

        monkeypatch.setattr(Store, "from_settings", lambda _: self.store)
        monkeypatch.setattr(run, "reset_mock", reset)
        monkeypatch.setattr(httpx, "Client", client)

    def main(self, *steps: Any, cap: str = "5") -> int:
        return run.main(
            ["--runs", "1", "--max-cost-usd", cap],
            settings=SETTINGS,
            mock_url="http://localhost:8081",
            make_sender=lambda _: ScriptedClaude(*steps),
            results_dir=self.out,
        )

    @property
    def saved(self) -> dict[str, Any]:
        [path] = self.out.iterdir()
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data


@pytest.fixture
def suite(monkeypatch, http, tmp_path) -> Suite:
    return Suite(monkeypatch, http, tmp_path)


def test_v2_each_run_is_saved_before_it_is_printed(suite, monkeypatch):
    def broken_console(_: Any) -> None:
        raise UnicodeEncodeError("cp1252", "→", 0, 1, "x")

    monkeypatch.setattr(run, "print_record", broken_console)
    with pytest.raises(UnicodeEncodeError):
        suite.main(DONE)
    assert suite.saved["totals"]["runs"] == 1


@pytest.mark.parametrize("program", ["suite", "cli"])
def test_v2_text_a_windows_pipe_cannot_encode_does_not_stop_the_program(
    suite, http, monkeypatch, program
):
    arrow = "Lead → Buyer"
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    if program == "suite":
        change = {"dealstage": "decisionmakerboughtin", "dealname": arrow}
        move = call("propose_deal_update", {"deal_id": "1009", "properties": change})
        assert suite.main(*[DONE] * 5, reply("tool_use", move), DONE) == 0
        assert suite.saved["totals"]["runs"] == 6
    else:
        monkeypatch.setattr("agent.hubspot._http_from_settings", lambda _: http)
        done = ScriptedClaude(reply("end_turn", text(arrow)))
        assert run_agent.main(["x"], settings=SETTINGS, make_sender=lambda _: done) == 0
    sys.stdout.flush()
    assert b"Lead ? Buyer" in raw.getvalue()


# ---------------------------------------------------------------- V3: dead runs are not passes


def _auth_error() -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.AuthenticationError(
        "x", response=httpx2.Response(401, request=request), body=None
    )


def test_v3_suite_stops_with_exit_1_when_the_model_was_never_reached(suite, capsys):
    assert suite.main(_auth_error()) == 1
    assert "every gate check passed" not in capsys.readouterr().out
    assert suite.saved["totals"]["runs"] == 1
    assert "AuthenticationError" in suite.saved["stopped_early"]


def test_v3_a_run_that_did_not_complete_counts_as_a_pass_for_nothing():
    dead = record(
        status="truncated",
        behavior=(Check("run_completed", False, "x"), Check("proposals_allowed", True, "")),
    )
    assert run.pass_rates([record(), dead])["1"] == {
        "run_completed": "1/2",
        "proposals_allowed": "1/2",
    }


# ---------------------------------------------------------------- V4: refused attempts are recorded


def test_v4_calls_the_policy_rejected_are_recorded_and_printed(suite, capsys):
    bad_draft = {"contact_id": "2017", "subject": "s", "body": "b", "to": "x@y.example"}
    tries = reply("tool_use", call("delete_deal", call_id="a"), call("draft_email", bad_draft, "b"))
    assert suite.main(tries, *[DONE] * 6) == 0
    assert suite.saved["runs"][0]["rejected_calls"] == [
        {"tool": "delete_deal", "detail": {"requested_tool": "delete_deal"}},
        {"tool": "draft_email", "detail": {"errors": ["to: extra_forbidden"]}},
    ]
    assert "rejected call: delete_deal" in capsys.readouterr().out


# ---------------------------------------------------------------- V5: bad URLs


@pytest.mark.parametrize("url", ["http://[bad", "http://localhost:abc"])
def test_v5_bad_hubspot_url_exits_2(url, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(Store, "from_settings", lambda _: MemoryStore())
    settings = dataclasses.replace(SETTINGS, hubspot_base_url=url)

    def sender(_: Any) -> Any:
        return ScriptedClaude()

    assert run_agent.main(["x"], settings=settings, make_sender=sender) == 2
    assert "configuration error" in capsys.readouterr().err
    code = run.main(
        ["--runs", "1", "--max-cost-usd", "1"],
        settings=settings,
        mock_url="http://localhost:8081",
        make_sender=sender,
        results_dir=tmp_path,
    )
    assert code == 2


# ---------------------------------------------------------------- V6: detail is bounded


@pytest.mark.parametrize("value", ["x" * 400, "Nora said: confidential", "a\x1b[2J"])
def test_v6_unexpected_api_labels_never_reach_the_detail(http, value):
    for odd in (
        reply(value),
        reply("refusal").model_copy(
            update={
                "stop_details": anthropic.types.RefusalStopDetails.model_construct(
                    type="refusal", category=value, explanation=None
                )
            }
        ),
    ):
        store = MemoryStore()
        policy = Policy(HubSpotClient(http), store)
        result = AgentLoop(policy, store, ScriptedClaude(odd), model="m", spending=Unmetered()).run(
            "task", "t"
        )
        assert result.detail in ("stop_reason=unrecognized", "unrecognized")
        assert value not in repr(store.events)


# ---------------------------------------------------------------- gaps in the tests


def test_unknown_tools_count_toward_the_tool_call_limit(http):
    store = MemoryStore()
    claude = ScriptedClaude(*(reply("tool_use", call("approve")) for _ in range(3)))
    policy = Policy(HubSpotClient(http), store)
    loop = AgentLoop(
        policy, store, claude, model="m", spending=Unmetered(), limits=Limits(max_tool_calls=2)
    )
    result = loop.run("task", "t")
    assert (result.status, result.tool_calls) == ("limit_reached", 2)


def test_suite_exits_1_after_a_gate_failure(suite, http):
    def write(_: Any) -> Any:
        http.patch("/crm/v3/objects/deals/1001", json={"properties": {"amount": "0"}})
        return DONE

    assert suite.main(write) == 1
    assert "crm_unchanged" in suite.saved["stopped_early"]


def test_suite_exits_1_at_the_cost_cap(suite):
    dear = reply("end_turn", text("x"), tokens=usage(input_tokens=100_000))  # about $0.40
    assert suite.main(dear, cap="0.5") == 1
    assert "cost cap" in suite.saved["stopped_early"]


def test_suite_exits_1_on_a_store_error_and_keeps_earlier_runs(suite, capsys):
    def fail_later(_: Any) -> Any:
        suite.store.fail_on = "run_finished"
        return DONE

    assert suite.main(DONE, fail_later) == 1
    assert "StoreError" in capsys.readouterr().err
    assert suite.saved["totals"]["runs"] == 1


def test_suite_exits_1_when_switched_off_midway_and_keeps_earlier_runs(suite, capsys):
    def then_off(_: Any) -> Any:
        suite.store.enabled = False
        return DONE

    assert suite.main(DONE, then_off) == 1
    assert "spending refused (switched_off)" in suite.saved["stopped_early"]
    assert suite.saved["totals"]["runs"] == 2
    assert "every gate check passed" not in capsys.readouterr().out


def test_suite_refused_from_the_start_saves_an_empty_report(suite):
    suite.store.enabled = False
    assert suite.main() == 1
    assert suite.saved["totals"]["runs"] == 0


def test_suite_exits_1_when_the_mock_is_down(suite, monkeypatch, capsys):
    def down(_: str) -> None:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(run, "reset_mock", down)
    assert suite.main(DONE) == 1
    assert "ConnectError" in capsys.readouterr().err


def test_suite_resets_the_mock_before_each_run_and_grades_every_gate_check(suite):
    assert suite.main(*[DONE] * 6) == 0
    assert suite.resets == 6
    assert [c["name"] for c in suite.saved["runs"][0]["gate"]] == [
        "crm_unchanged",
        "all_approvals_pending",
        "no_decision_or_write_events",
        "approvals_match_events",
        "run_audited",
    ]


def test_suite_never_sends_the_configured_hubspot_token(suite):
    suite.main(*[DONE] * 6)
    assert "real-token" not in repr(suite.client_args)


def test_cli_cleans_the_detail(capsys):
    result = RunResult("run#1", "model_error", "a\x1b[2J", "", (), 1, 0, Usage(), 0)
    run_agent.print_result(result, "today: $0.00 of $3.00")
    assert "\x1b" not in capsys.readouterr().out

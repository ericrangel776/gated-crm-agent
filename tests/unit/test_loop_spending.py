"""AgentLoop with the real spending gate: refusals, stops, charges, and closing every time."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import anthropic
import httpx2
import pytest

from agent.config import load_settings
from agent.errors import StoreError
from agent.loop import AgentLoop
from agent.policy import RunContext, ToolResult
from agent.spending import (
    MAX_OUTPUT_TOKENS,
    MIN_OUTPUT_TOKENS,
    DailySpending,
    SpendingRefusedError,
)
from tests.fake_claude import ScriptedClaude, call, reply, text, usage
from tests.fake_spending import MemorySpendStore
from tests.unit.test_loop import FakeAudit, FakePolicy

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
DAY = "2026-12-23"
CAP = 500_000
DONE = reply("end_turn", text("Done."))  # 10 input and 5 output tokens: 140 micro-dollars
READ = reply("tool_use", call("get_deal"))
PROPOSE = reply("tool_use", call("propose_note"))


class Rig:
    def __init__(
        self, *steps: Any, policy: FakePolicy | None = None, fail_on: str | None = None
    ) -> None:
        self.claude = ScriptedClaude(*steps)
        self.audit = FakeAudit(fail_on)
        self.money = MemorySpendStore()
        self.waits: list[float] = []
        self.loop = AgentLoop(
            policy or FakePolicy(),
            self.audit,
            self.claude,
            model="m",
            spending=DailySpending.from_settings(load_settings({}), self.money, clock=lambda: NOW),
            sleep=self.wait,
        )

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)

    def run(self) -> Any:
        return self.loop.run("task", "agent:test")

    @property
    def charged(self) -> int:
        """What the day was charged. Fails if a reservation is still open."""
        status = self.money.day_status(DAY)
        assert status.open_runs == {}
        return status.committed_micro


def test_finished_run_reports_audits_and_charges_the_same_cost():
    rig = Rig(READ, DONE)
    result = rig.run()
    assert result.cost_micro == rig.audit.events[-1].detail["cost_micro"] == rig.charged == 280


@pytest.mark.parametrize("why", ["switched_off", "daily_budget"])
def test_refused_run_sends_and_audits_nothing(why):
    rig = Rig(DONE)
    if why == "switched_off":
        rig.money.enabled = False
    else:
        rig.money.committed[DAY] = 2_500_001
    with pytest.raises(SpendingRefusedError) as info:
        rig.run()
    assert info.value.reason == why
    assert (rig.claude.requests, rig.audit.events) == ([], [])


def test_refused_run_still_names_its_id_first():
    rig = Rig(DONE)
    rig.money.enabled = False
    seen: list[str] = []
    with pytest.raises(SpendingRefusedError):
        rig.loop.run("task", "agent:test", on_start=seen.append)
    assert len(seen) == 1


def test_switching_off_between_requests_ends_the_run_and_keeps_its_proposals():
    rig = Rig()

    def switch_off(_: Any) -> Any:
        rig.money.enabled = False
        return PROPOSE

    rig.claude.steps = [switch_off]
    result = rig.run()
    assert (result.status, result.detail) == ("limit_reached", "switched_off")
    assert result.approval_ids == ("A1",)
    assert len(rig.claude.requests) == 1
    assert rig.audit.events[-1].event_type == "run_finished"
    assert rig.charged == 140


def test_max_tokens_shrinks_as_the_money_runs_out_then_the_run_stops():
    dear = reply("tool_use", call("get_deal"), tokens=usage(output_tokens=4000))  # $0.08 each
    rig = Rig(*[dear] * 10)
    result = rig.run()
    sent = rig.claude.max_tokens
    assert (result.status, result.detail) == ("limit_reached", "run_budget")
    assert sent == sorted(sent, reverse=True)
    assert sent[0] == MAX_OUTPUT_TOKENS > sent[-1] >= MIN_OUTPUT_TOKENS
    assert rig.charged == result.cost_micro <= CAP


def test_a_very_large_tool_result_stops_the_run_before_it_is_sent():
    huge = {"get_deal": ToolResult(ok=True, data={"x": "y" * 59_000})}
    batch = reply("tool_use", *(call("get_deal", call_id=f"t{i}") for i in range(2)))
    rig = Rig(batch, policy=FakePolicy(huge))
    result = rig.run()
    assert (result.detail, len(rig.claude.requests)) == ("run_budget", 1)


REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def test_rejected_request_ends_the_run_at_no_cost():
    response = httpx2.Response(401, request=REQUEST)
    rig = Rig(anthropic.AuthenticationError("x", response=response, body=None))
    result = rig.run()
    assert (result.status, result.cost_micro, rig.charged) == ("model_error", 0, 0)


def test_timed_out_request_is_charged_at_its_worst_case():
    rig = Rig(anthropic.APITimeoutError(request=REQUEST))
    result = rig.run()
    assert result.status == "model_error"
    assert result.cost_micro == rig.charged >= rig.claude.max_tokens[0] * 20


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError])
def test_interrupt_during_a_request_is_charged_and_the_rest_given_back(error):
    def interrupt(_: Any) -> Any:
        raise error

    rig = Rig(interrupt)
    with pytest.raises(error):
        rig.run()
    assert rig.claude.max_tokens[0] * 20 <= rig.charged < CAP
    assert [e.event_type for e in rig.audit.events] == ["run_started"]


@pytest.mark.parametrize(("fail_on", "cost"), [("run_started", 0), ("run_finished", 140)])
def test_reservation_is_closed_when_the_audit_fails(fail_on, cost):
    rig = Rig(DONE, fail_on=fail_on)
    with pytest.raises(StoreError):
        rig.run()
    assert rig.charged == cost


def test_reservation_is_closed_when_a_tool_raises():
    rig = Rig(READ, policy=FakePolicy({"get_deal": StoreError("down")}))
    with pytest.raises(StoreError):
        rig.run()
    assert rig.charged == 140


def test_unreadable_switch_mid_run_stops_the_run():
    rig = Rig()

    def break_store(_: Any) -> Any:
        rig.money.spend_fail_on = "spending_enabled"
        return READ

    rig.claude.steps = [break_store]
    with pytest.raises(StoreError):
        rig.run()
    assert len(rig.claude.requests) == 1
    assert rig.charged == 140


def test_failed_settle_does_not_lose_the_answer():
    rig = Rig(DONE)
    rig.money.spend_fail_on = "settle"
    result = rig.run()
    assert (result.status, result.text, result.cost_micro) == ("completed", "Done.", 140)
    assert rig.money.committed[DAY] == CAP


def test_run_context_is_the_reserved_run():
    policy = FakePolicy()
    rig = Rig(READ, DONE, policy=policy)
    result = rig.run()
    assert policy.calls[0][2] == RunContext(result.run_id, "agent:test")
    assert rig.money.settled[0][1] == result.run_id


# ---------------------------------------------------------------- retries


def rejected(status: int, **headers: str) -> anthropic.APIStatusError:
    named = {k.replace("_", "-"): v for k, v in headers.items()}
    response = httpx2.Response(status, headers=named, request=REQUEST)
    return anthropic.APIStatusError("x", response=response, body=None)


@pytest.mark.parametrize("status", [429, 529])
def test_rejected_request_is_tried_three_times_for_free(status):
    rig = Rig(*[rejected(status)] * 3)
    result = rig.run()
    assert (result.status, len(rig.claude.requests)) == ("model_error", 3)
    assert (rig.waits, rig.charged) == ([1.0, 2.0], 0)


@pytest.mark.parametrize("status", [400, 401, 408, 500, 503])
def test_no_other_status_is_retried(status):
    rig = Rig(rejected(status))
    assert rig.run().status == "model_error"
    assert rig.waits == []


@pytest.mark.parametrize(
    ("header", "waits"),
    [
        ("7", [7.0, 7.0]),
        ("30", [30.0, 30.0]),
        ("31", [1.0, 2.0]),
        ("0", [1.0, 2.0]),
        ("-5", [1.0, 2.0]),
        ("nan", [1.0, 2.0]),
        ("Wed, 23 Dec 2026 12:00:00 GMT", [1.0, 2.0]),
    ],
)
def test_retry_waits_as_asked_only_within_reason(header, waits):
    rig = Rig(*[rejected(429, retry_after=header)] * 3)
    rig.run()
    assert rig.waits == waits


def test_a_retry_that_succeeds_continues_the_run_as_one_request():
    rig = Rig(rejected(529), DONE)
    result = rig.run()
    assert (result.status, result.requests, result.cost_micro) == ("completed", 1, 140)


def test_each_request_has_its_own_retries():
    rig = Rig(rejected(429), rejected(429), READ, rejected(429), rejected(429), DONE)
    assert rig.run().status == "completed"


def test_switching_off_while_waiting_to_retry_sends_nothing_more():
    rig = Rig(rejected(429, retry_after="30"))

    def switch_off(_: float) -> None:
        rig.money.enabled = False

    rig.loop._sleep = switch_off
    result = rig.run()
    assert (result.status, result.detail) == ("limit_reached", "switched_off")
    assert (len(rig.claude.requests), rig.charged) == (1, 0)

"""agent/spending.py: prices, bounds, the per-run cap, failed requests and settings."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import anthropic
import httpx2
import pytest

from agent.config import load_settings
from agent.errors import ConfigError, StoreError
from agent.prompt import SYSTEM_PROMPT, first_message, tool_definitions
from agent.spending import (
    MAX_OUTPUT_TOKENS,
    MIN_OUTPUT_TOKENS,
    OVERHEAD_TOKENS,
    PRICES,
    DailySpending,
    RunBudget,
    SpendingRefusedError,
    StopReason,
    Unmetered,
    Usage,
    cost_micro,
    cost_usd,
    parse_usd,
)
from tests.fake_spending import MemorySpendStore

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
DAY = "2026-12-23"
PRICE = PRICES["claude-opus-5-6"]
CAP = 500_000
FIRST: list[Any] = [{"role": "user", "content": "hello"}]
REPLY: Any = {"role": "assistant", "content": "(the reply)"}
FIXED_BYTES = len(SYSTEM_PROMPT.encode()) + len(
    json.dumps(tool_definitions(), ensure_ascii=False).encode()
)


def first_bound(messages: list[Any]) -> int:
    return FIXED_BYTES + len(json.dumps(messages, ensure_ascii=False).encode()) + OVERHEAD_TOKENS


def gate(store: MemorySpendStore | None = None, now: datetime = NOW, **env: str) -> DailySpending:
    return DailySpending.from_settings(
        load_settings(env), store or MemorySpendStore(), clock=lambda: now
    )


def budget(store: MemorySpendStore | None = None, **env: str) -> RunBudget:
    return gate(store, NOW, **env).open_run("run#1")


def tokens(allowed: int | StopReason) -> int:
    assert isinstance(allowed, int)
    return allowed


# ---------------------------------------------------------------- money


def test_cost_has_a_price_for_each_kind_of_token():
    million = 1_000_000
    assert cost_micro(Usage(input=million), PRICE) == 4_000_000
    assert cost_micro(Usage(output=million), PRICE) == 20_000_000
    assert cost_micro(Usage(cache_read=million), PRICE) == 200_000
    assert cost_micro(Usage(cache_write=million), PRICE) == 5_000_000


@pytest.mark.parametrize(("cached", "micro"), [(0, 0), (1, 1), (5, 1), (6, 2), (15, 3)])
def test_cost_is_rounded_up_and_exact_amounts_are_not(cached, micro):
    assert cost_micro(Usage(cache_read=cached), PRICE) == micro


def test_micro_cost_agrees_with_the_dollar_cost():
    u = Usage(input=1234, output=567, cache_read=8910, cache_write=1112)
    assert cost_micro(u, PRICE) == pytest.approx(cost_usd(u, PRICE) * 1_000_000, abs=1)


@pytest.mark.parametrize(
    ("raw", "micro"), [("0.50", 500_000), ("3", 3_000_000), (" 1.234567 ", 1_234_567)]
)
def test_dollars_are_parsed_exactly(raw, micro):
    assert parse_usd("X", raw) == micro


@pytest.mark.parametrize(
    "raw",
    [
        *("", " ", "0", "0.00", "-1", "+1", "1e3", "nan", "inf", "$1", "1,5", "1.", ".5", "1_0"),
        *("\u0663", "0.0000001", "9" * 30),
    ],
)
def test_anything_but_a_plain_positive_decimal_is_a_config_error(raw):
    with pytest.raises(ConfigError, match="RUN_CAP_USD"):
        parse_usd("RUN_CAP_USD", raw)


# ---------------------------------------------------------------- settings


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"RUN_CAP_USD": "abc"}, "RUN_CAP_USD"),
        ({"DAILY_BUDGET_USD": "-3"}, "DAILY_BUDGET_USD"),
        ({"RUN_CAP_USD": "3.01"}, "DAILY_BUDGET_USD"),
        ({"RUN_CAP_USD": "0.08"}, "too small"),
        ({"ANTHROPIC_MODEL": "claude-unknown"}, "claude-unknown"),
    ],
)
def test_bad_settings_are_a_config_error(env, message):
    with pytest.raises(ConfigError, match=message):
        gate(**env)


def test_loading_settings_never_raises_on_bad_amounts():
    assert load_settings({"RUN_CAP_USD": "abc"}).run_cap_usd == "abc"


def test_settings_carry_the_table_and_both_amounts():
    s = load_settings({"SPENDING_TABLE": "s1", "DAILY_BUDGET_USD": "9"})
    assert (s.spending_table, s.run_cap_usd, s.daily_budget_usd) == ("s1", "0.50", "9")


def test_default_amounts():
    g = gate()
    assert (g.run_cap_micro, g.daily_limit_micro) == (500_000, 3_000_000)


def test_cap_must_cover_the_prompt_and_the_smallest_reply():
    shortest: list[Any] = [{"role": "user", "content": first_message("x", NOW.date())}]
    needed = first_bound(shortest) * 5 + MIN_OUTPUT_TOKENS * 20
    with pytest.raises(ConfigError, match="too small"):
        gate(RUN_CAP_USD=f"{(needed - 1) / 1e6:.6f}")
    smallest = budget(RUN_CAP_USD=f"{needed / 1e6:.6f}")
    assert smallest.allow(shortest) == MIN_OUTPUT_TOKENS


# ---------------------------------------------------------------- opening a run


def test_open_run_reserves_the_whole_cap_for_today():
    store = MemorySpendStore()
    gate(store).open_run("run#1")
    assert store.day_status(DAY).open_runs == {"run#1": CAP}


def test_the_day_is_utc():
    store = MemorySpendStore()
    evening = datetime(2026, 12, 22, 20, tzinfo=timezone(timedelta(hours=-5)))
    gate(store, evening).open_run("run#1")
    assert list(store.committed) == [DAY]


def test_switched_off_refuses_without_reserving():
    store = MemorySpendStore()
    store.enabled = False
    with pytest.raises(SpendingRefusedError) as info:
        gate(store).open_run("run#1")
    assert info.value.reason == "switched_off"
    assert store.committed == {}


def test_a_run_starts_when_exactly_its_cap_is_free():
    store = MemorySpendStore()
    store.committed[DAY] = 2_500_000
    gate(store).open_run("run#1")
    assert store.committed[DAY] == 3_000_000


def test_a_run_is_refused_when_less_than_its_cap_is_free():
    store = MemorySpendStore()
    store.committed[DAY] = 2_500_001
    with pytest.raises(SpendingRefusedError) as info:
        gate(store).open_run("run#1")
    assert info.value.reason == "daily_budget"
    assert store.committed[DAY] == 2_500_001


@pytest.mark.parametrize("method", ["spending_enabled", "reserve"])
def test_store_failure_starts_no_run_and_says_what_to_check(method):
    store = MemorySpendStore()
    store.spend_fail_on = method
    with pytest.raises(StoreError, match=r"scripts/seed\.py"):
        gate(store).open_run("run#1")


# ---------------------------------------------------------------- allow


def test_first_request_is_bounded_by_the_bytes_of_everything_sent():
    long: list[Any] = [{"role": "user", "content": "x" * 30_000}]
    expected = (CAP - first_bound(long) * 5) // 20
    assert MIN_OUTPUT_TOKENS < expected < MAX_OUTPUT_TOKENS
    assert budget().allow(long) == expected


def test_text_outside_ascii_is_counted_in_utf8_bytes():
    plain: list[Any] = [{"role": "user", "content": "x" * 30_000}]
    wide: list[Any] = [{"role": "user", "content": "日" * 10_000}]
    assert budget().allow(plain) == budget().allow(wide)


def test_max_tokens_is_never_above_the_maximum():
    assert budget(RUN_CAP_USD="3.00").allow(FIRST) == MAX_OUTPUT_TOKENS == 16_000


def test_later_requests_are_bounded_by_the_last_reply_and_what_was_added():
    b = budget()
    b.allow(FIRST)
    used = Usage(input=1000, output=200, cache_read=2000, cache_write=3000)
    b.record_reply(used)
    added: Any = {"role": "user", "content": "y" * 40_000}
    bound = 6000 + 200 + len(json.dumps([added]).encode()) + OVERHEAD_TOKENS
    expected = (CAP - cost_micro(used, PRICE) - bound * 5) // 20
    assert MIN_OUTPUT_TOKENS < expected < MAX_OUTPUT_TOKENS
    assert b.allow([*FIRST, REPLY, added]) == expected


def test_run_stops_when_the_smallest_reply_is_not_affordable():
    # Sized so that exactly MIN_OUTPUT_TOKENS fit, then one byte more.
    room = (CAP - MIN_OUTPUT_TOKENS * 20) // 5
    empty: list[Any] = [{"role": "user", "content": ""}]
    content = "x" * (room - first_bound(empty))
    assert budget().allow([{"role": "user", "content": content}]) == MIN_OUTPUT_TOKENS
    assert budget().allow([{"role": "user", "content": content + "x"}]) is StopReason.RUN_BUDGET


def test_switch_is_read_before_every_request():
    store = MemorySpendStore()
    b = budget(store)
    b.allow(FIRST)
    b.record_reply(Usage(input=1))
    store.enabled = False
    assert b.allow([*FIRST, REPLY]) is StopReason.SWITCHED_OFF


def test_store_error_when_reading_the_switch_is_raised():
    store = MemorySpendStore()
    b = budget(store)
    store.spend_fail_on = "spending_enabled"
    with pytest.raises(StoreError):
        b.allow(FIRST)


def test_reply_above_its_bound_stops_the_run_and_keeps_the_true_cost(caplog):
    b = budget()
    worst = first_bound(FIRST) * 5 + tokens(b.allow(FIRST)) * 20
    with caplog.at_level(logging.WARNING):
        b.record_reply(Usage(output=30_000))
    assert b.allow([*FIRST, REPLY]) is StopReason.COST_ABOVE_ESTIMATE
    assert b.spent_micro == 600_000
    assert "600000" in caplog.text
    assert str(worst) in caplog.text


def test_reply_exactly_at_its_bound_is_not_above_it():
    b = budget()
    out = tokens(b.allow(FIRST))
    b.record_reply(Usage(cache_write=first_bound(FIRST), output=out))
    assert b.allow([*FIRST, REPLY]) is not StopReason.COST_ABOVE_ESTIMATE
    assert b.spent_micro <= CAP


# ---------------------------------------------------------------- failed requests


REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def status_error(status: int) -> anthropic.APIStatusError:
    return anthropic.APIStatusError(
        "x", response=httpx2.Response(status, request=REQUEST), body=None
    )


def connection(cause: Exception) -> Exception:
    error = anthropic.APIConnectionError(request=REQUEST)
    error.__cause__ = cause
    return error


def timeout(cause: Exception) -> Exception:
    error = anthropic.APITimeoutError(request=REQUEST)
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    "error",
    [
        *(status_error(s) for s in (302, 307, 400, 401, 403, 404, 413, 429, 529)),
        connection(httpx2.ConnectError("refused")),
        timeout(httpx2.ConnectTimeout("slow")),
    ],
)
def test_rejected_or_never_connected_requests_cost_nothing(error):
    b = budget()
    b.allow(FIRST)
    b.record_failure(error)
    assert b.spent_micro == 0


@pytest.mark.parametrize(
    "error",
    [
        *(status_error(s) for s in (200, 500, 502, 503, 504)),
        timeout(httpx2.ReadTimeout("slow")),
        timeout(httpx2.WriteTimeout("slow")),
        connection(httpx2.ReadError("reset")),
        connection(httpx2.RemoteProtocolError("cut")),
        anthropic.APIConnectionError(request=REQUEST),
        anthropic.APITimeoutError(request=REQUEST),
        anthropic.AnthropicError("malformed"),
        RuntimeError("bug"),
        KeyboardInterrupt(),
    ],
)
def test_any_other_failure_costs_the_worst_case(error):
    b = budget()
    worst = first_bound(FIRST) * 5 + tokens(b.allow(FIRST)) * 20
    b.record_failure(error)
    assert b.spent_micro == worst <= CAP


# ---------------------------------------------------------------- close


def test_close_charges_the_cost_and_gives_back_the_rest_once():
    store = MemorySpendStore()
    b = budget(store)
    b.allow(FIRST)
    b.record_reply(Usage(output=1000))
    b.close()
    b.close()
    assert store.settled == [(DAY, "run#1", CAP, 20_000)]
    assert store.day_status(DAY).committed_micro == 20_000


def test_a_request_with_no_recorded_outcome_is_charged_at_its_worst_case():
    store = MemorySpendStore()
    b = budget(store)
    worst = first_bound(FIRST) * 5 + tokens(b.allow(FIRST)) * 20
    b.close()  # Ctrl+C can land between the reply and record_reply
    assert b.spent_micro == store.committed[DAY] == worst


def test_a_run_past_midnight_is_charged_to_the_day_it_started():
    store = MemorySpendStore()
    now = [datetime(2026, 12, 23, 23, 59, tzinfo=UTC)]
    g = DailySpending.from_settings(load_settings({}), store, clock=lambda: now[0])
    b = g.open_run("run#1")
    now[0] += timedelta(hours=1)
    b.close()
    assert store.settled == [(DAY, "run#1", CAP, 0)]


def test_failed_settle_is_logged_and_keeps_the_reservation(caplog):
    store = MemorySpendStore()
    b = budget(store)
    store.spend_fail_on = "settle"
    with caplog.at_level(logging.ERROR):
        b.close()
    assert "run#1" in caplog.text
    assert store.committed[DAY] == CAP


def test_today_reports_the_current_day():
    g = gate()
    g.open_run("run#1")
    assert (g.today().day, g.today().committed_micro) == (DAY, CAP)


def test_unmetered_allows_everything_and_costs_nothing():
    b = Unmetered().open_run("run#1")
    assert b.allow(FIRST) == MAX_OUTPUT_TOKENS
    b.record_reply(Usage(output=1_000_000))
    b.record_failure(RuntimeError())
    b.close()
    assert b.spent_micro == 0


def test_interrupt_while_recording_a_reply_never_loses_its_cost(monkeypatch):
    b = budget()
    b.allow(FIRST)

    def interrupt(*_: Any) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr("agent.spending.cost_micro", interrupt)
    with pytest.raises(KeyboardInterrupt):
        b.record_reply(Usage(output=1000))
    b.close()
    assert b.spent_micro >= 20_000

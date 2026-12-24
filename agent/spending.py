"""What a run may spend: a cap per run, a daily budget and an off switch.

A run reserves its whole cap from the day's budget before it starts, and gives back what it did
not use when it ends. So runs started together cannot share the same dollars, and a killed run
stays charged in full until the next UTC day.

Inside a run, each request's worst case is checked before it is sent: an upper bound on the
prompt, plus the whole `max_tokens` it is allowed to write. The cap holds as long as
- a token is at least one UTF-8 byte of text,
- PRICES is right, and
- a rejected request (3xx, 4xx, 529) and one that never connected are free.
Every other failure is charged at its worst case, because it may have been billed.

Money is whole micro-dollars, rounded up. Dollars per million tokens is the same number as
micro-dollars per token.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal, Protocol

import anthropic
import httpx2
from anthropic.types import MessageParam

from agent.config import Settings
from agent.errors import ConfigError, StoreError
from agent.prompt import SYSTEM_PROMPT, first_message, tool_definitions

log = logging.getLogger(__name__)

MAX_OUTPUT_TOKENS = 16_000
MIN_OUTPUT_TOKENS = 4_000  # with less room than this, a reply is likely to be cut off
OVERHEAD_TOKENS = 1_000  # tool-use text and message framing we cannot see
MICRO = 1_000_000

RefusalReason = Literal["switched_off", "daily_budget"]


@dataclass(frozen=True)
class Usage:
    """Token counts, of one reply or of a whole run. `input` is the uncached part only."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    @property
    def total(self) -> int:
        return self.input + self.output + self.cache_read + self.cache_write


@dataclass(frozen=True)
class Price:
    """USD per million tokens."""

    input: float
    output: float
    cache_read: float
    cache_write: float


# https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-23).
# cache_write is the 5-minute price, the only kind agent/loop.py asks for.
PRICES: Mapping[str, Price] = {
    "claude-opus-5-6": Price(input=4.0, output=20.0, cache_read=0.20, cache_write=5.0),
}


def cost_usd(usage: Usage, price: Price) -> float:
    return (
        usage.input * price.input
        + usage.output * price.output
        + usage.cache_read * price.cache_read
        + usage.cache_write * price.cache_write
    ) / 1_000_000


def _rate(usd_per_million: float) -> Decimal:
    """Micro-dollars per token, exact: 0.2 as a float is slightly more than 0.2."""
    return Decimal(str(usd_per_million))


def cost_micro(usage: Usage, price: Price) -> int:
    """Whole micro-dollars, rounded up."""
    return math.ceil(
        usage.input * _rate(price.input)
        + usage.output * _rate(price.output)
        + usage.cache_read * _rate(price.cache_read)
        + usage.cache_write * _rate(price.cache_write)
    )


def parse_usd(name: str, raw: str) -> int:
    """A plain positive decimal such as "0.50", in micro-dollars. ConfigError otherwise."""
    value = raw.strip()
    if re.fullmatch(r"[0-9]{1,9}(\.[0-9]{1,6})?", value):
        micro = int(Decimal(value) * MICRO)
        if micro > 0:
            return micro
    raise ConfigError(f"{name} must be a positive dollar amount such as 0.50")


def format_usd(micro: int, places: int = 2) -> str:
    return f"${Decimal(micro) / MICRO:.{places}f}"


class SpendingRefusedError(Exception):
    """No run was started."""

    def __init__(self, reason: RefusalReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class StopReason(StrEnum):
    """Why a run in progress may not send another request."""

    RUN_BUDGET = "run_budget"
    SWITCHED_OFF = "switched_off"
    COST_ABOVE_ESTIMATE = "cost_above_estimate"


@dataclass(frozen=True)
class DayStatus:
    day: str  # "2026-12-23", UTC
    committed_micro: int  # settled costs plus open reservations
    open_runs: Mapping[str, int]  # run id -> reserved micro-dollars


class SpendStore(Protocol):
    """The shared record of the switch and each day (Store satisfies it)."""

    def spending_enabled(self) -> bool: ...

    def reserve(self, day: str, run_id: str, amount: int, daily_limit: int) -> bool: ...

    def settle(self, day: str, run_id: str, reserved: int, actual: int) -> None: ...

    def day_status(self, day: str) -> DayStatus: ...


class RunBudget(Protocol):
    """One run's money. Call `allow` before each request, then one `record_*`."""

    def allow(self, messages: Sequence[MessageParam]) -> int | StopReason:
        """The `max_tokens` for the next request, or why it must not be sent."""
        ...

    def record_reply(self, usage: Usage) -> None:
        """`usage` is this reply's, not the run's total."""
        ...

    def record_failure(self, exc: BaseException) -> None: ...

    def close(self) -> None:
        """Charge the real cost and give back the rest. Safe to call twice."""
        ...

    @property
    def spent_micro(self) -> int: ...


class SpendingGate(Protocol):
    def open_run(self, run_id: str) -> RunBudget:
        """SpendingRefusedError or StoreError if the run may not start."""
        ...


def _json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8", "surrogatepass"))


def _fixed_tokens() -> int:
    """Upper bound for what every request holds besides the messages."""
    return len(SYSTEM_PROMPT.encode("utf-8")) + _json_bytes(tool_definitions()) + OVERHEAD_TOKENS


def _is_free(exc: BaseException) -> bool:
    """True if the request was rejected or never reached Anthropic."""
    if isinstance(exc, anthropic.APIStatusError):
        return 300 <= exc.status_code < 500 or exc.status_code == 529
    if isinstance(exc, anthropic.APIConnectionError):
        return isinstance(exc.__cause__, httpx2.ConnectError | httpx2.ConnectTimeout)
    return False


class _MeteredRun:
    def __init__(
        self, store: SpendStore, price: Price, *, day: str, run_id: str, cap_micro: int
    ) -> None:
        self._store = store
        self._price = price
        self._day = day
        self._run_id = run_id
        self._cap = cap_micro
        self._spent = 0
        self._in_flight = 0  # worst case of a request whose outcome is not recorded yet
        self._sent = 0  # messages in the last request
        # After a reply: how many messages it answered, and the tokens of those plus the reply.
        self._known: tuple[int, int] | None = None
        self._above_estimate = False
        self._closed = False

    @property
    def spent_micro(self) -> int:
        return self._spent

    def allow(self, messages: Sequence[MessageParam]) -> int | StopReason:
        self._charge_in_flight()
        if self._above_estimate:
            return StopReason.COST_ABOVE_ESTIMATE
        if not self._store.spending_enabled():
            return StopReason.SWITCHED_OFF
        # cache_write is the dearest way to bill an input token.
        input_cost = math.ceil(self._prompt_bound(messages) * _rate(self._price.cache_write))
        output_rate = _rate(self._price.output)
        max_tokens = min(
            MAX_OUTPUT_TOKENS, int((self._cap - self._spent - input_cost) // output_rate)
        )
        if max_tokens < MIN_OUTPUT_TOKENS:
            return StopReason.RUN_BUDGET
        self._in_flight = input_cost + math.ceil(max_tokens * output_rate)
        self._sent = len(messages)
        return max_tokens

    def _prompt_bound(self, messages: Sequence[MessageParam]) -> int:
        if self._known is None:
            return _fixed_tokens() + _json_bytes(list(messages))
        answered, tokens = self._known
        # The message right after them is Claude's reply, already counted as its output tokens.
        return tokens + _json_bytes(list(messages[answered + 1 :])) + OVERHEAD_TOKENS

    def record_reply(self, usage: Usage) -> None:
        worst = self._in_flight
        cost = cost_micro(usage, self._price)
        # In this order, Ctrl+C in between charges too much, never too little.
        self._spent += cost
        self._in_flight = 0
        self._known = (self._sent, usage.total)
        if cost > worst:
            self._above_estimate = True
            log.warning(
                "run %s: a reply cost %d micro-dollars, above its bound of %d; stopping the run",
                self._run_id,
                cost,
                worst,
            )

    def record_failure(self, exc: BaseException) -> None:
        if _is_free(exc):
            self._in_flight = 0
        self._charge_in_flight()

    def _charge_in_flight(self) -> None:
        self._spent += self._in_flight
        self._in_flight = 0

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._charge_in_flight()
        try:
            self._store.settle(self._day, self._run_id, self._cap, self._spent)
        except StoreError as exc:
            # Raising would lose the finished run's answer. The reservation stays: safe.
            log.error(
                "run %s cost %d micro-dollars but was not settled, so %d stay charged to %s: %s",
                self._run_id,
                self._spent,
                self._cap,
                self._day,
                exc,
            )


def _utc_now() -> datetime:
    return datetime.now(UTC)


class DailySpending:
    """The real gate: the switch, the daily budget and a capped budget for each run."""

    def __init__(
        self,
        store: SpendStore,
        price: Price,
        *,
        run_cap_micro: int,
        daily_limit_micro: int,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._store = store
        self._price = price
        self.run_cap_micro = run_cap_micro
        self.daily_limit_micro = daily_limit_micro
        self._clock = clock

    @classmethod
    def from_settings(
        cls, s: Settings, store: SpendStore, *, clock: Callable[[], datetime] = _utc_now
    ) -> DailySpending:
        """ConfigError for a bad amount, or a model whose price is not known."""
        run_cap = parse_usd("RUN_CAP_USD", s.run_cap_usd)
        daily = parse_usd("DAILY_BUDGET_USD", s.daily_budget_usd)
        if run_cap > daily:
            raise ConfigError("RUN_CAP_USD must not be above DAILY_BUDGET_USD")
        price = PRICES.get(s.anthropic_model)
        if price is None:
            raise ConfigError(f"no price for model {s.anthropic_model!r}, so it cannot be capped")
        shortest = [{"role": "user", "content": first_message("x", clock().date())}]
        prompt = _fixed_tokens() + _json_bytes(shortest)
        smallest = Usage(cache_write=prompt, output=MIN_OUTPUT_TOKENS)
        if run_cap < cost_micro(smallest, price):
            raise ConfigError("RUN_CAP_USD is too small for even one request")
        return cls(store, price, run_cap_micro=run_cap, daily_limit_micro=daily, clock=clock)

    def open_run(self, run_id: str) -> RunBudget:
        day = self._day()
        try:
            enabled = self._store.spending_enabled()
            reserved = enabled and self._store.reserve(
                day, run_id, self.run_cap_micro, self.daily_limit_micro
            )
        except StoreError as exc:
            raise StoreError(f"{exc}. Is the stack up, and has scripts/seed.py run?") from exc
        if not enabled:
            raise SpendingRefusedError(
                "switched_off",
                "spending is switched off. Turn it on with `python -m scripts.spending on`",
            )
        if not reserved:
            raise SpendingRefusedError(
                "daily_budget",
                f"less than {format_usd(self.run_cap_micro)} is left of the "
                f"{format_usd(self.daily_limit_micro)} budget for {day} (UTC). It resets at "
                "midnight UTC; `python -m scripts.spending status` shows what used it",
            )
        return _MeteredRun(
            self._store, self._price, day=day, run_id=run_id, cap_micro=self.run_cap_micro
        )

    def today(self) -> DayStatus:
        return self._store.day_status(self._day())

    def _day(self) -> str:
        return self._clock().astimezone(UTC).date().isoformat()


class _FreeRun:
    spent_micro = 0

    def allow(self, messages: Sequence[MessageParam]) -> int | StopReason:
        return MAX_OUTPUT_TOKENS

    def record_reply(self, usage: Usage) -> None:
        return None

    def record_failure(self, exc: BaseException) -> None:
        return None

    def close(self) -> None:
        return None


class Unmetered:
    """No limits and no record. Only for scripted senders, which make no Claude call."""

    def open_run(self, run_id: str) -> RunBudget:
        return _FreeRun()

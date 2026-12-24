"""Random runs, billed as harshly as the assumptions allow: no run ever records more than its cap,
and no day ever commits more than its budget.

The assumptions (see agent/spending.py): a token is at least one byte of what is sent, plus at
most OVERHEAD_TOKENS that we cannot see, and a reply never passes `max_tokens`.
"""

from __future__ import annotations

import json
import random
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import anthropic
import httpx2
import pytest
from anthropic.types import Message, MessageParam

from agent.config import load_settings
from agent.loop import AgentLoop, RunResult
from agent.policy import RunContext, ToolResult
from agent.prompt import SYSTEM_PROMPT, tool_definitions
from agent.spending import OVERHEAD_TOKENS, DailySpending, SpendingRefusedError
from tests.fake_claude import call, reply, usage
from tests.fake_spending import MemorySpendStore
from tests.unit.test_loop import FakeAudit

CAP, DAILY = 500_000, 3_000_000
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
FIXED_BYTES = len(SYSTEM_PROMPT.encode()) + len(
    json.dumps(tool_definitions(), ensure_ascii=False).encode()
)


class CheckedStore(MemorySpendStore):
    """Checks both limits at every change, not only at the end."""

    def reserve(self, day: str, run_id: str, amount: int, daily_limit: int) -> bool:
        granted = super().reserve(day, run_id, amount, daily_limit)
        assert self.committed.get(day, 0) <= DAILY
        return granted

    def settle(self, day: str, run_id: str, reserved: int, actual: int) -> None:
        assert 0 <= actual <= CAP
        super().settle(day, run_id, reserved, actual)
        assert self.committed[day] <= DAILY


class RandomTools:
    def __init__(self, rng: random.Random) -> None:
        self.rng = rng

    def execute(self, tool: str, raw_input: Mapping[str, Any], ctx: RunContext) -> ToolResult:
        size = self.rng.choice([0, 50, 2_000, 20_000, 59_000])
        return ToolResult(ok=True, data={"x": self.rng.choice(["a", "é", '"']) * size})


class World:
    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.store = CheckedStore()
        self.gate = DailySpending.from_settings(load_settings({}), self.store, clock=lambda: NOW)
        self.results: list[RunResult] = []
        self.refused = 0

    def run(self, depth: int = 0) -> None:
        claude = RandomClaude(self, depth)
        loop = AgentLoop(
            RandomTools(self.rng),
            FakeAudit(),
            claude,
            model="m",
            spending=self.gate,
            sleep=lambda _: None,
        )
        try:
            self.results.append(loop.run("x" * self.rng.choice([1, 500, 4000]), "agent:test"))
        except SpendingRefusedError:
            self.refused += 1
        except KeyboardInterrupt:
            pass


class RandomClaude:
    def __init__(self, world: World, depth: int) -> None:
        self.world, self.depth = world, depth
        self.context = 0  # tokens of the last request and its reply
        # A greedy model writes all it may and is billed for every byte.
        self.greedy = world.rng.random() < 0.5

    def share(self, most: int) -> int:
        return most if self.greedy else self.world.rng.randint(0, most)

    def __call__(self, messages: Sequence[MessageParam], max_tokens: int) -> Message:
        rng = self.world.rng
        if self.depth < 3 and rng.random() < 0.15:
            self.world.run(self.depth + 1)  # another run starts while this one waits
        if rng.random() < 0.08:
            raise self.failure()
        added = len(json.dumps([messages[-1]], ensure_ascii=False).encode()) + OVERHEAD_TOKENS
        if self.context == 0:
            added += FIXED_BYTES
        prompt = self.context + self.share(added)
        output = self.share(max_tokens) if rng.random() < 0.7 else rng.randint(1, 400)
        self.context = prompt + output
        cached = 0 if self.greedy else rng.randint(0, prompt)
        fresh = 0 if self.greedy else rng.randint(0, prompt - cached)
        tokens = usage(
            input_tokens=fresh,
            output_tokens=output,
            cache_read_input_tokens=cached,
            cache_creation_input_tokens=prompt - cached - fresh,
        )
        if rng.random() < 0.1:
            return reply("end_turn", tokens=tokens)
        calls = [call("get_deal", call_id=f"t{i}") for i in range(rng.randint(1, 3))]
        return reply("tool_use", *calls, tokens=tokens)

    def failure(self) -> BaseException:
        status = self.world.rng.choice([400, 429, 500, 529])
        response = httpx2.Response(status, request=REQUEST)
        return self.world.rng.choice(
            [
                anthropic.APIStatusError("x", response=response, body=None),
                anthropic.APITimeoutError(request=REQUEST),
                KeyboardInterrupt(),
            ]
        )


@pytest.mark.parametrize("seed", range(60))
def test_no_run_passes_its_cap_and_no_day_its_budget(seed: int) -> None:
    world = World(seed)
    for _ in range(12):
        world.run()
    assert all(r.cost_micro <= CAP for r in world.results)
    assert all(r.detail != "cost_above_estimate" for r in world.results)
    status = world.store.day_status("2026-12-23")
    assert status.open_runs == {}
    assert status.committed_micro == sum(actual for *_, actual in world.store.settled) <= DAILY


def test_the_random_runs_reach_both_limits() -> None:
    worlds = [World(seed) for seed in range(20)]
    for world in worlds:
        for _ in range(12):
            world.run()
    results = [r for w in worlds for r in w.results]
    assert max(r.cost_micro for r in results) > CAP * 0.95
    assert any(r.detail == "run_budget" for r in results)
    assert any(w.refused for w in worlds)

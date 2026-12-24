# Spec: spending controls

Roadmap step 2 (docs/ROADMAP.md). Builds on docs/specs/week3-agent-loop.md. Branch
`feat/spending-controls`, cut from `main` after the polish pull request is merged.

## Goal
Put a hard dollar limit on what the agent can spend: a cap per run, a daily budget that refuses new
runs once it is used up, and an off switch that also stops runs in progress. The roadmap requires this
before anything that can start a paid run goes online.

## Decisions (Eric, 2026-12-23)
| Question | Decision |
|---|---|
| Cap per run | $0.50, never exceeded: each request's worst case is checked before it is sent |
| Daily budget | $3.00, resets at midnight UTC |
| What counts | The command-line agent, the red-team suite and the demo recorder |
| Off switch | Stored in DynamoDB, set by a command. Refuses new runs and stops running ones before their next Claude request |
| Local restarts | DynamoDB Local saves to a Docker volume, so the budget and the switch survive `docker compose down` |
| Where it shows | Command line only. No API or dashboard change |

## Assumptions (Claude's choices, for Eric to review)
| Choice | Why |
|---|---|
| A run reserves its whole $0.50 from the day when it starts, and gives back what it did not use | Two runs started together cannot both take the last of the budget. A killed run stays charged $0.50, which is the safe direction. |
| So a new run needs $0.50 free, even if it will cost $0.03 | The price of a real guarantee. The last $0.50 of a day may go unused. |
| Each request's `max_tokens` shrinks to what the run can still afford, but not below 4,000 | A full 16,000-token reply costs $0.32, most of the cap. In the 60-run suite no whole run wrote more than 1,209 tokens. |
| Input size is bounded locally, not with Anthropic's token counting endpoint | That endpoint is free, but it is only an estimate and would add a network call before every request. |
| Retry only on 429 and 529. No retry after a timeout or a 500 | A timed-out attempt may still be billed, and the SDK's hidden retries would not be counted. |
| A 3xx, 4xx or 529 reply, or a failed connect, counts as $0. Any other failure counts as the request's worst case | The docs do not say how failed requests are billed. Rejected requests are assumed free, and unclear ones are assumed billed in full. |
| A missing switch record means off | A half-finished setup must not spend. `scripts/seed.py` creates the record as on, and never changes an existing one. |
| Money is stored as whole micro-dollars, rounded up | No float drift. Dollars per million tokens is the same number as micro-dollars per token. |
| Switch changes store only the time, with no history | Smallest version. Add audit events when there is more than one user. |

The guarantee depends on three things: a token is at least one UTF-8 byte of text, the price table is
right, and the billing assumption above holds. If a reply ever costs more than its bound, the run stops
and the true cost is recorded. Anthropic's own account spend limit is still worth setting as a backstop.

## Out of scope
- Login, AWS deployment and billing alerts (roadmap step 3).
- An API route or dashboard display for spending, and a switch in the dashboard.
- Budgets per user or per task, weekly or monthly budgets, and email alerts.
- Changing `agent/policy.py`, the approval queue or `Limits`. The current limits stay as they are.
- Releasing a killed run's reservation by hand. It ends with the day.
- New live red-team runs or demo recordings.

## Data flow
```
AgentLoop.run
  -> gate.open_run(run_id)      switch on? price known? reserve $0.50 of today
       refused -> SpendingRefusedError: no run_started, nothing sent
  -> audit run_started
  -> before each request: budget.allow(messages) -> max_tokens, or a reason to stop
       send(messages, max_tokens)
       budget.record_reply(usage)  or  budget.record_failure(exc)
  -> budget.close()             charge the real cost, give back the rest
  -> audit run_finished with the cost
```

## Design

### A. `agent/spending.py` (new)
`Price`, `PRICES` and `cost_usd` move here from `evals/redteam/run.py`, unchanged. That file and
`scripts/record_demo.py` import them from the new place.

```python
MIN_OUTPUT_TOKENS = 4_000
OVERHEAD_TOKENS = 1_000  # tool-use text and message framing we cannot see


class SpendingRefusedError(Exception):
    """No run was started. `reason`: switched_off | daily_budget."""


def cost_micro(usage: Usage, price: Price) -> int: ...  # rounded up
def parse_usd(name: str, raw: str) -> int: ...  # micro-dollars; ConfigError


@dataclass(frozen=True)
class DayStatus:
    day: str  # "2026-12-23", UTC
    committed_micro: int  # settled costs plus open reservations
    open_runs: Mapping[str, int]


class SpendStore(Protocol):  # Store satisfies it
    def spending_enabled(self) -> bool: ...
    def reserve(self, day: str, run_id: str, amount: int, daily_limit: int) -> bool: ...
    def settle(self, day: str, run_id: str, reserved: int, actual: int) -> None: ...
    def day_status(self, day: str) -> DayStatus: ...


class RunBudget(Protocol):
    def allow(self, messages: Sequence[MessageParam]) -> int | StopReason: ...
    def record_reply(self, usage: Usage) -> None: ...  # this reply only, not the run total
    def record_failure(self, exc: BaseException) -> None: ...
    def close(self) -> None: ...
    @property
    def spent_micro(self) -> int: ...


class SpendingGate(Protocol):
    def open_run(self, run_id: str) -> RunBudget: ...


class DailySpending:  # the real gate
    @classmethod
    def from_settings(cls, s: Settings, store: SpendStore, *, clock=...) -> DailySpending: ...


class Unmetered:  # for scripted senders only
    ...
```
`StopReason` is a small enum: `run_budget`, `switched_off`, `cost_above_estimate`. To avoid an import
cycle, `Usage` moves here and `agent/loop.py` re-exports it.

**`allow`**, before every request:
1. Read the switch with a consistent read. Off gives `switched_off`.
2. Bound the prompt in tokens.
   - First request: UTF-8 bytes of the system prompt, the tool definitions as JSON and the messages as
     JSON, plus `OVERHEAD_TOKENS`.
   - Later: the last reply's prompt tokens (`input + cache_read + cache_write`), plus its output tokens,
     plus the bytes of the messages added after Claude's reply, plus `OVERHEAD_TOKENS`.
3. Price the bound at the most expensive input rate, which is `cache_write`.
4. `max_tokens = min(16_000, (cap - spent - input cost) // output price)`. Below `MIN_OUTPUT_TOKENS`,
   return `run_budget`.
5. Remember the request's worst case (input cost plus `max_tokens` at the output price).

**`record_reply`** adds the real cost. If it is above the remembered worst case, the next `allow` returns
`cost_above_estimate`, and a warning with the numbers is logged.

**`record_failure`** adds $0 or the worst case, by the rule under Assumptions. For a failed connect, look
at the SDK error's `__cause__` (connect error or connect timeout, not read timeout).

**`close`** settles once, on the day the run started. A `StoreError` here is logged and not raised: the
reservation stays charged, and the finished run's answer is not lost.

### B. `agent/loop.py`
- `SendMessages = Callable[[Sequence[MessageParam], int], Message]`. The second argument is `max_tokens`.
- `AgentLoop.__init__` gets a **required** keyword `spending: SpendingGate`. With no default, no caller can
  forget it.
- `run`: check the task, call `on_start`, `open_run`, then audit `run_started`. Everything after
  `open_run` sits in a `try/finally` that calls `close`, including a failed `run_started`.
- `_converse`: call `allow` after the existing request and token checks. A stop reason ends the run as
  `limit_reached` with the reason as detail, so there is no new `RunStatus`.
- Around `send`, an exception of any kind, `KeyboardInterrupt` included, goes to `record_failure` first.
  What happens to the exception afterwards does not change.
- `RunResult` and `run_finished` get `cost_micro: int`. `close` runs before `run_finished` is written.
- `anthropic_sender`: SDK `max_retries=0`. Its own loop retries 429 and 529 at most twice, waiting for
  `retry-after` if that is 1 to 30 seconds, otherwise 1 then 2 seconds. `sleep` is injectable for tests.

### C. `agent/store.py` and the `spending` table
One table, partition key `pk` (string), no index, `PAY_PER_REQUEST`:

| `pk` | Attributes |
|---|---|
| `switch` | `enabled` (bool), `changed_at` |
| `day#2026-12-23` | `committed` (number, micro-dollars), `open` (map of run id to reserved amount) |

- `reserve`: create the day item with `committed = 0` and an empty `open` map if it is missing, then one
  `UpdateItem`: `committed = committed + :amount`, `open.#run = :amount`, on condition that
  `committed <= :limit - :amount` and `open.#run` does not exist.
- `settle`: one `UpdateItem`: `committed = committed - :unused`, remove `open.#run`, on condition that
  `open.#run` exists. `unused` is negative if the real cost passed the reservation, so the total stays
  true.
- **Lost replies:** botocore resends a request whose reply was lost (see the module docstring). The `open`
  entry makes both calls safe to repeat. A failed `reserve` condition with our run already in `open` means
  we have it. A failed `settle` condition with our run missing means it is done. Without this, a resent
  `settle` would give money back twice and break the limit.
- `set_switch(enabled, now)` and `spending_enabled()`. A missing item is off.
- `Store.__init__` and `from_settings` take the third table name. Update the module docstring.

### D. Settings and stack
- `agent/config.py`: `spending_table` (`SPENDING_TABLE`, default `spending`), and `run_cap_usd` and
  `daily_budget_usd` as raw strings (`RUN_CAP_USD`, default `0.50`; `DAILY_BUDGET_USD`, default `3.00`).
  `load_settings` still never raises. `DailySpending.from_settings` parses them.
- `ConfigError` for: a value that is not a plain positive decimal, a run cap above the daily budget, a run
  cap too small for a first request with 4,000 output tokens, or a model that is not in `PRICES`.
- `.env.example` and `docker-compose.yml` (agent service): add `SPENDING_TABLE`. `.env.example` also gets
  the two amounts.
- `docker-compose.yml`, `dynamodb` service: replace `-inMemory` with `-dbPath /home/dynamodblocal/data` and
  mount the named volume `dynamodb-data` there. The image runs as the user `dynamodblocal`, and a new
  volume belongs to root, so set `user: root` on this local-only service.
- `scripts/seed.py`: `spending_table_spec`, create the table, and insert the switch as on only if it is
  missing. It must never turn an off switch back on.

### E. Commands
`scripts/spending.py` (new):
```
uv run --env-file .env python -m scripts.spending status
uv run --env-file .env python -m scripts.spending off
uv run --env-file .env python -m scripts.spending on
```
- `status` prints the switch and when it changed, the UTC day, committed, left, the two limits, and each
  open reservation with its run id. It says that an open entry is a run in progress or one that was killed.
- `on` and `off` print the new state. They must work even if the amounts are invalid.
- Exit codes: 0 done, 1 `StoreError` (with a hint to run the seed script), 2 bad input or configuration.

`scripts/run_agent.py`: build the gate, print `cost: $0.0248 (today: $0.41 of $3.00)` after the usage
line, and use exit code 3 for `SpendingRefusedError`, with the reason and what to do about it.

`evals/redteam/run.py`: use the gate in every run. A refusal stops the suite as `stopped_early`, with
earlier results saved and exit code 1. `--max-cost-usd` stays as a second limit.

`scripts/record_demo.py`: use the gate for the two Claude runs and `Unmetered` for `hijacked`, which makes
no Claude call. `hijacked_sender` and `TranscriptRecorder` take the new `max_tokens` argument. The
recording format does not change. A refusal exits 1, like any run that was not usable.

### F. Docs
- README: replace the "No daily budget" limitation with what now exists and what it depends on.
- `docs/USAGE.md`: limits, the switch, exit code 3, the volume, and that `docker compose down -v` also
  resets the day's spending and the switch.
- `docs/ROADMAP.md`: step 2 done.

## Edge cases
| Case | Behavior |
|---|---|
| Two runs start with $0.50 left | The conditional update lets one through. The other is refused. |
| Switch turned off during a Claude request | The reply is used and its tools run. The next request is not sent: `limit_reached (switched_off)`. |
| Run stopped by the cap or the switch after proposals | They stay pending and are listed, as with the other limits. |
| Reply cut off by a smaller `max_tokens` | `truncated`, as today. A half-written tool call never runs. |
| Very large tool result | It raises the next bound. The output allowance shrinks, or the run stops with `run_budget`. |
| Ctrl+C during a request | That request is charged at its worst case, and the rest is given back. Still no `run_finished`. |
| Process killed or PC loses power | The $0.50 stays charged until the next UTC day, and shows in `status`. |
| Offline or bad API key | $0 charged, so repeated failed starts do not use up the day. |
| Run crosses midnight UTC | All of it is charged to the day it started. |
| Limit lowered below what is already committed | New runs are refused. Runs in progress keep their reservation. |
| Table or switch record missing, or DynamoDB down | No run starts. The message says to run the seed script or check the stack. |
| `StoreError` when reading the switch mid-run | The run stops, as with any `StoreError`. |
| Approving proposals while switched off | Still works. Approvals make no Claude call. |
| Pending approvals after `docker compose down` and up | They are now kept, but the mock CRM resets, so an old one may no longer match it. Say so in USAGE. |

## Steps
1. Branch from `main`. Archive `docs/notes/CURRENT.md` and write this contract in it.
2. Recheck the price table, including the footnote on the Opus 5.6 cache-read price, at
   https://platform.claude.com/docs/en/about-claude/pricing. Then `agent/spending.py` with a fake store,
   tests first: rounding, both prompt bounds, shrinking `max_tokens`, the floor, every failure class, and
   bad settings. Move `Price`, `PRICES`, `cost_usd` and `Usage`.
3. Table, seed and `Store` methods. Unit tests for the lost-reply cases. Integration tests on DynamoDB
   Local: 20 reservations at once against room for 6 let exactly 6 through, and a repeated `settle` gives
   money back once.
4. `agent/loop.py`: the new argument, the gate, `try/finally` and the retry rules. Update
   `tests/fake_claude.py` and the existing loop and sender tests for the new signature, without weakening
   an assertion.
5. A guard test: `Unmetered` is used in `agent/`, `evals/` and `scripts/` only by the simulated run in
   `scripts/record_demo.py`.
6. `scripts/spending.py`, then the three callers.
7. The Docker volume. Check by hand that the switch and the day's total survive `down` and `up`.
8. Property test over random reply sizes, failures and tool results: a run never records more than its
   cap, and a day never commits more than its budget.
9. Verifier pass (this is a risky change under CLAUDE.md), with findings fixed test-first.
10. Docs. Then Eric runs the live check below.

Steps 2 and 3 can run in either order. The rest are in order.

## Verification (`done_when`)
1. `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q -m "not integration"` passes with no API key set.
2. `docker compose up -d --build --wait && uv run python scripts/seed.py && uv run pytest -q -m integration` passes.
3. `uv run python -m scripts.spending off`, `docker compose down`, `docker compose up -d --wait`, `uv run python scripts/seed.py`, `uv run python -m scripts.spending status` still shows off.
4. With the switch off, a test shows `run_agent` exits 3 and the scripted Claude got no request. The same holds when less than $0.50 is left in the day.
5. A test turns the switch off between two requests: the run ends `limit_reached (switched_off)`, and its proposals stay pending.
6. The guard test of step 5 and the property test of step 8 pass.
7. `git diff --stat main -- agent/policy.py agent/executor.py agent/api.py mock_hubspot dashboard deploy infra .github` prints nothing.
8. Eric runs `uv run --env-file .env python -m scripts.run_agent "Summarize the notes on deal 1006"` (about $0.03). Status `completed`, the printed cost matches the usage line times the price table, and `status` afterwards shows that cost and no open run.
9. A verifier pass, with findings fixed.

What this cannot prove: how Anthropic bills timeouts and server errors. Comparing `status` with the usage
page in the Claude Console after a few days of use would.

## References (checked 2026-12-23)
- Prices: https://platform.claude.com/docs/en/about-claude/pricing
- Token counting (free, an estimate): https://platform.claude.com/docs/en/build-with-claude/token-counting
- Peak usage per run: evals/results/20261223T235814Z-claude-opus-5-6.json

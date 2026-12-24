"""Show today's spending, or switch the agent's spending on or off.

    uv run python -m scripts.spending status|on|off

`off` refuses new runs and stops running ones before their next Claude request. It stays off,
also after a restart of the stack, until someone runs `on`.

Exit codes: 0 done, 1 DynamoDB failed, 2 bad input or configuration.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from agent.config import Settings, load_settings
from agent.errors import ConfigError, StoreError
from agent.spending import format_usd, parse_usd
from agent.store import Store
from scripts.run_agent import clean


def print_switch(store: Store) -> None:
    switch = store.switch_status()
    if switch.changed_at is None:
        print("switch: off (no record: run scripts/seed.py, or `on`)")
    else:
        state = "on" if switch.enabled else "off"
        print(clean(f"switch: {state} (changed {switch.changed_at})"))


def print_status(store: Store, settings: Settings, now: datetime) -> None:
    run_cap = parse_usd("RUN_CAP_USD", settings.run_cap_usd)
    daily = parse_usd("DAILY_BUDGET_USD", settings.daily_budget_usd)
    day = store.day_status(now.astimezone(UTC).date().isoformat())

    print_switch(store)
    print(f"day: {day.day} (UTC)")
    print(f"committed: {format_usd(day.committed_micro, 4)} of {format_usd(daily)}")
    print(f"left: {format_usd(max(daily - day.committed_micro, 0), 4)}")
    print(f"cap per run: {format_usd(run_cap)}")
    print(f"open reservations: {len(day.open_runs)}")
    for run_id, reserved in day.open_runs.items():
        print(clean(f"  {run_id}  {format_usd(reserved)}"))
    if day.open_runs:
        print("An open reservation is a run in progress, or one that was killed.")


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    parser = argparse.ArgumentParser(description="The agent's spending switch and daily total.")
    parser.add_argument("command", choices=["status", "on", "off"])
    command: str = parser.parse_args(argv).command

    settings = settings or load_settings()
    try:
        store = Store.from_settings(settings)
        if command == "status":
            print_status(store, settings, clock())
        else:
            store.set_switch(command == "on", clock())
            print_switch(store)
    except StoreError as exc:
        print(f"{exc}. Is the stack up, and has scripts/seed.py run?", file=sys.stderr)
        return 1
    except (ConfigError, ValueError) as exc:  # ValueError: a malformed endpoint
        print(f"configuration error: {exc}. See .env.example.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

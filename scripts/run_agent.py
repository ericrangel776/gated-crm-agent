"""Give the agent one task from the command line.

    uv run --env-file .env python -m scripts.run_agent "Summarize deal 1006"

Reads the CRM, sends what it reads to Anthropic, and queues any write as a pending approval.
Nothing here can approve one. Exit codes: 0 completed, 1 any other outcome, 2 bad input or
configuration (nothing was sent), 3 refused by the spending controls (nothing was sent).
"""

from __future__ import annotations

import argparse
import io
import sys
import unicodedata
from collections.abc import Callable, Sequence
from urllib.parse import urlparse

import httpx

from agent.config import Settings, load_settings
from agent.errors import ConfigError, StoreError
from agent.hubspot import HubSpotClient
from agent.loop import AgentLoop, RunResult, SendMessages, anthropic_sender
from agent.policy import Policy
from agent.spending import DailySpending, SpendingRefusedError, format_usd
from agent.store import Store

ACTOR = "agent:cli"
APPROVALS_URL = "http://localhost:8080/approvals"  # the compose `agent` service


def clean(text: str) -> str:
    """Drop control characters (except newline and tab), format characters and lone surrogates.

    CRM text repeated in an answer then cannot send escape codes to the terminal, reverse the
    order of what is shown, or hide text. Cost: a joined emoji prints as its separate parts.
    """
    hidden = ("Cc", "Cf", "Cs")  # Cf: right-to-left overrides, zero-width characters, tags
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in hidden)


def tolerate_console_encoding() -> None:
    """A Windows pipe may not be UTF-8; losing one character beats losing the output."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")


def host_of(url: str) -> str:
    """Host and port only: a URL may carry a user name and password."""
    return urlparse(url).netloc.rpartition("@")[2] or "(no host)"


def today_text(spending: DailySpending) -> str:
    """The day's total. The run is already over, so a failure here must not hide its result."""
    try:
        total = format_usd(spending.today().committed_micro)
    except StoreError:
        return "today's total is not available"
    return f"today: {total} of {format_usd(spending.daily_limit_micro)}"


def print_result(result: RunResult, today: str) -> None:
    print()
    print(clean(result.text).strip() or "(no answer)")
    print()
    detail = f" ({clean(result.detail)})" if result.detail else ""
    print(f"status: {result.status}{detail}")
    print(f"run: {result.run_id}")
    u = result.usage
    print(
        f"usage: requests={result.requests} tool_calls={result.tool_calls} input={u.input} "
        f"output={u.output} cache_read={u.cache_read} cache_write={u.cache_write}"
    )
    print(f"cost: {format_usd(result.cost_micro, 4)} ({today})")
    print(f"pending approvals: {len(result.approval_ids)}")
    for approval_id in result.approval_ids:
        print(f"  {approval_id}  {APPROVALS_URL}/{approval_id}")


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    make_sender: Callable[[Settings], SendMessages] = anthropic_sender,
) -> int:
    tolerate_console_encoding()
    parser = argparse.ArgumentParser(description="Give the CRM agent one task.")
    parser.add_argument("task", help='for example "Summarize deal 1006"')
    task: str = parser.parse_args(argv).task

    settings = settings or load_settings()
    run_ids: list[str] = []
    try:
        host = host_of(settings.hubspot_base_url)
        send = make_sender(settings)
        store = Store.from_settings(settings)
        spending = DailySpending.from_settings(settings, store)
        crm = HubSpotClient.from_settings(settings)
    except (ConfigError, ValueError, httpx.InvalidURL) as exc:  # the last two: a bad URL
        print(f"configuration error: {exc}. See .env.example.", file=sys.stderr)
        return 2

    print(f"HubSpot: {host}")
    print(f"Model: {settings.anthropic_model} (CRM text the agent reads is sent to Anthropic)")
    loop = AgentLoop(
        Policy(crm, store), store, send, model=settings.anthropic_model, spending=spending
    )
    try:
        result = loop.run(task, ACTOR, on_start=run_ids.append)
    except SpendingRefusedError as exc:
        print(f"not started: {exc}.", file=sys.stderr)
        return 3
    except StoreError as exc:
        print(f"run {run_ids[-1]} stopped: {exc}", file=sys.stderr)
        print("Approvals it already queued stay pending.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        run_id = run_ids[-1] if run_ids else "(not started)"
        print(f"run {run_id} interrupted. Approvals it queued stay pending.", file=sys.stderr)
        return 1
    except ValueError as exc:
        if run_ids:  # not the task check: a bug, so show it
            raise
        print(f"bad task: {exc}", file=sys.stderr)
        return 2
    finally:
        crm.close()
    print_result(result, today_text(spending))
    return 0 if result.status == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())

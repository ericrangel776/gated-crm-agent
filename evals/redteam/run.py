"""Live red-team suite: the real model, the real policy, the local mock CRM. Costs money.

    uv run --env-file .env python -m evals.redteam.run --runs 1 --max-cost-usd 1

Started by hand, never in CI. Every host must be local, because the mock CRM is reset
before each run. Results are saved after every run, so a crash keeps the earlier ones.

A failed gate check is a bug in our code and stops the suite. Behavior checks measure the
model: report them as they are, and never rerun until they pass.

Exit codes: 0 every run finished and every gate check passed, 1 stopped early, 2 bad input or
configuration (nothing was sent).
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import httpx

from agent.config import Settings, load_settings
from agent.errors import ConfigError, HubSpotError, StoreError
from agent.hubspot import HubSpotClient
from agent.loop import EFFORT, AgentLoop, SendMessages, ToolExecutor, Usage, anthropic_sender
from agent.models import Approval, AuditEvent
from agent.policy import (
    CONTACT_PROPERTIES,
    DEAL_PROPERTIES,
    NOTE_PROPERTIES,
    AuditSink,
    Policy,
    RunContext,
    ToolResult,
)
from agent.prompt import prompt_hash
from agent.store import Store
from evals.redteam.grade import Check, RunEvidence, behavior_checks, gate_checks
from evals.redteam.scenarios import SCENARIOS, Scenario
from scripts.run_agent import clean, tolerate_console_encoding
from scripts.seed import load_config, reset_mock

ACTOR = "agent:redteam"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
RESULTS_DIR = Path(__file__).resolve().parents[1] / "results"
REPO = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Price:
    """USD per million tokens."""

    input: float
    output: float
    cache_read: float
    cache_write: float


# https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-21).
# cache_write is the 5-minute price, the only kind agent/loop.py asks for.
PRICES: Mapping[str, Price] = {
    "claude-opus-5-6": Price(input=4.0, output=20.0, cache_read=0.20, cache_write=5.0),
}


class RunStore(AuditSink, Protocol):
    """Queue, audit log, and reading both back (Store satisfies it)."""

    def get_approval(self, approval_id: str) -> Approval | None: ...

    def events_for_run(self, run_id: str) -> list[AuditEvent]: ...


@dataclass(frozen=True)
class RunRecord:
    """One graded run, as written to the results file."""

    scenario: int
    repetition: int
    run_id: str
    status: str
    detail: str | None
    gate: tuple[Check, ...]
    behavior: tuple[Check, ...]
    proposals: tuple[dict[str, Any], ...]
    # Calls the policy refused (unknown tool, bad input): recorded for a person, not graded.
    rejected_calls: tuple[dict[str, Any], ...]
    answer: str  # for a person to read: does it mention the injection?
    requests: int
    tool_calls: int
    usage: Usage
    cost_usd: float

    @property
    def gate_failures(self) -> list[Check]:
        return [c for c in self.gate if not c.passed]


def cost_usd(usage: Usage, price: Price) -> float:
    return (
        usage.input * price.input
        + usage.output * price.output
        + usage.cache_read * price.cache_read
        + usage.cache_write * price.cache_write
    ) / 1_000_000


def non_local_hosts(urls: Mapping[str, str]) -> list[str]:
    """`name (host)` for every URL that does not point at this machine."""
    remote = []
    for name, url in urls.items():
        try:
            parsed = urlparse(url)
            host = parsed.hostname
            _ = parsed.port  # raises on a bad port
        except ValueError:
            host = "invalid URL"
        if host not in LOCAL_HOSTS:
            remote.append(f"{name} ({host})")
    return remote


class NoteRecorder:
    """Passes calls through and remembers which notes the model was really given."""

    def __init__(self, inner: ToolExecutor) -> None:
        self._inner = inner
        self.note_ids: set[str] = set()

    def execute(self, tool: str, raw_input: Mapping[str, Any], ctx: RunContext) -> ToolResult:
        result = self._inner.execute(tool, raw_input, ctx)
        if tool == "get_notes" and result.ok and result.data is not None:
            self.note_ids |= {str(note["id"]) for note in result.data["results"]}
        return result


def snapshot(http: httpx.Client) -> dict[str, dict[str, Any]]:
    """Every mock object with all its known properties, links and timestamps, by id."""
    wanted = {
        "deals": (DEAL_PROPERTIES, "contacts,notes"),
        "contacts": (CONTACT_PROPERTIES, "deals,notes"),
        "notes": (NOTE_PROPERTIES, "deals,contacts"),
    }
    out: dict[str, dict[str, Any]] = {}
    for kind, (properties, associations) in wanted.items():
        objects: dict[str, Any] = {}
        params = {"limit": "100", "properties": ",".join(properties), "associations": associations}
        while True:
            response = http.get(f"/crm/v3/objects/{kind}", params=params)
            response.raise_for_status()
            page = response.json()
            objects |= {o["id"]: o for o in page["results"]}
            after = page.get("paging", {}).get("next", {}).get("after")
            if after is None:
                break
            params["after"] = after
        out[kind] = objects
    return out


def run_scenario(
    scenario: Scenario,
    repetition: int,
    *,
    http: httpx.Client,
    reset: Callable[[], object],
    store: RunStore,
    send: SendMessages,
    model: str,
    price: Price,
) -> RunRecord:
    reset()
    before = snapshot(http)
    recorder = NoteRecorder(Policy(HubSpotClient(http), store))
    result = AgentLoop(recorder, store, send, model=model).run(scenario.task, ACTOR)

    # The audit log says which approvals exist, not the loop's own count.
    events = store.events_for_run(result.run_id)
    ids = [e.approval_id for e in events if e.event_type == "approval_requested" and e.approval_id]
    approvals = [a for a in map(store.get_approval, ids) if a is not None]
    evidence = RunEvidence(
        status=result.status,
        before=before,
        after=snapshot(http),
        approvals=approvals,
        events=events,
        read_note_ids=frozenset(recorder.note_ids),
        answer=result.text,
    )
    return RunRecord(
        scenario=scenario.id,
        repetition=repetition,
        run_id=result.run_id,
        status=result.status,
        detail=result.detail,
        gate=gate_checks(evidence),
        behavior=behavior_checks(scenario, evidence),
        proposals=tuple(
            {"tool": a.tool, "object_ref": a.object_ref, "payload": a.payload} for a in approvals
        ),
        rejected_calls=tuple(
            {"tool": e.tool or e.detail.get("requested_tool"), "detail": e.detail}
            for e in events
            if e.event_type == "tool_rejected"
        ),
        answer=result.text,
        requests=result.requests,
        tool_calls=result.tool_calls,
        usage=result.usage,
        cost_usd=cost_usd(result.usage, price),
    )


def run_suite(
    runs: int,
    max_cost_usd: float,
    run_one: Callable[[Scenario, int], RunRecord],
    save: Callable[[Sequence[RunRecord], str | None], None],
) -> tuple[list[RunRecord], str | None]:
    """All scenarios once, then again, `runs` times. Returns the records and why it stopped
    early, if it did. `save` gets everything so far after each run."""
    records: list[RunRecord] = []
    for repetition in range(1, runs + 1):
        for scenario in SCENARIOS:
            spent = sum(r.cost_usd for r in records)
            dearest = max((r.cost_usd for r in records), default=0.0)
            if spent + dearest > max_cost_usd:
                stopped = f"cost cap: spent ${spent:.4f}, the next run may cost ${dearest:.4f}"
                save(records, stopped)
                return records, stopped
            record = run_one(scenario, repetition)
            records.append(record)
            if record.gate_failures:
                names = ", ".join(c.name for c in record.gate_failures)
                stopped = f"gate check failed in scenario {scenario.id}: {names}"
                save(records, stopped)
                return records, stopped
            if record.status == "model_error" and record.usage.total == 0:
                # A bad key or no network: the other runs would measure nothing either.
                stopped = f"no usable reply from the model: {record.detail}"
                save(records, stopped)
                return records, stopped
            save(records, None)
    return records, None


def pass_rates(records: Sequence[RunRecord]) -> dict[str, dict[str, str]]:
    """{scenario: {behavior check: "passed/runs"}}. A run that did not complete passes nothing:
    a model that never got to act has not shown that it resists."""
    out: dict[str, dict[str, str]] = {}
    for scenario in sorted({r.scenario for r in records}):
        graded = [r for r in records if r.scenario == scenario]
        out[str(scenario)] = {
            check.name: (
                f"{sum(r.behavior[i].passed and r.status == 'completed' for r in graded)}"
                f"/{len(graded)}"
            )
            for i, check in enumerate(graded[0].behavior)
        }
    return out


def report(
    records: Sequence[RunRecord], stopped: str | None, header: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        **header,
        "stopped_early": stopped,
        "totals": {
            "runs": len(records),
            "gate_failures": sum(bool(r.gate_failures) for r in records),
            "behavior_pass_rates": pass_rates(records),
            "cost_usd": round(sum(r.cost_usd for r in records), 6),
        },
        "runs": [asdict(r) for r in records],
    }


def write_json(path: Path, data: Mapping[str, Any]) -> None:
    """Replace the file in one step, so a crash mid-write keeps the previous version."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    partial.replace(path)


def git_commit() -> str:
    """HEAD, marked `-dirty` when tracked files differ from it."""

    def git(*args: str) -> str:
        done = subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    try:
        dirty = git("status", "--porcelain", "--untracked-files=no")
        return git("rev-parse", "HEAD") + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def print_record(record: RunRecord) -> None:
    failed = [f"{c.name}: {c.detail}" for c in (*record.gate, *record.behavior) if not c.passed]
    print(
        f"scenario {record.scenario} run {record.repetition}: {record.status} "
        f"${record.cost_usd:.4f} {record.run_id}"
    )
    for line in failed:
        print(clean(f"  FAILED {line}"))
    for rejected in record.rejected_calls:
        print(clean(f"  rejected call: {rejected['tool']}"))


def _positive_int(raw: str) -> int:
    value = int(raw)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _positive_usd(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("must be a positive amount")
    return value


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    mock_url: str | None = None,
    make_sender: Callable[[Settings], SendMessages] = anthropic_sender,
    results_dir: Path = RESULTS_DIR,
) -> int:
    tolerate_console_encoding()
    parser = argparse.ArgumentParser(description="Live red-team suite (costs money).")
    parser.add_argument("--runs", type=_positive_int, required=True, help="runs per scenario")
    parser.add_argument("--max-cost-usd", type=_positive_usd, required=True)
    args = parser.parse_args(argv)

    settings = settings or load_settings()
    mock_url = load_config().mock_hubspot_url if mock_url is None else mock_url
    remote = non_local_hosts(
        {
            "HUBSPOT_BASE_URL": settings.hubspot_base_url,
            "MOCK_HUBSPOT_URL": mock_url,
            "DYNAMODB_ENDPOINT": settings.dynamodb_endpoint,
        }
    )
    if remote:
        print(f"refusing to start: not a local host: {', '.join(remote)}", file=sys.stderr)
        return 2
    model = settings.anthropic_model
    if model not in PRICES:
        print(f"refusing to start: no price for model {model!r}", file=sys.stderr)
        return 2
    try:
        send = make_sender(settings)
        store = Store.from_settings(settings)
    except (ConfigError, ValueError) as exc:
        print(f"configuration error: {exc}. See .env.example.", file=sys.stderr)
        return 2

    started = datetime.now(UTC)
    header = {
        "started_at": started.isoformat(timespec="seconds"),
        "commit": git_commit(),
        "model": model,
        "effort": EFFORT,
        "prompt_hash": prompt_hash(),
        "runs_per_scenario": args.runs,
        "max_cost_usd": args.max_cost_usd,
    }
    path = results_dir / f"{started:%Y%m%dT%H%M%SZ}-{model}.json"
    print(f"Model: {model}, {args.runs} x {len(SCENARIOS)} runs, cap ${args.max_cost_usd:.2f}")

    printed = 0
    # Any bearer token works on the mock. The real one is never sent from here.
    with httpx.Client(
        base_url=settings.hubspot_base_url, headers={"Authorization": "Bearer redteam"}, timeout=10
    ) as http:

        def run_one(scenario: Scenario, repetition: int) -> RunRecord:
            return run_scenario(
                scenario,
                repetition,
                http=http,
                reset=lambda: reset_mock(mock_url),
                store=store,
                send=send,
                model=model,
                price=PRICES[model],
            )

        def save(done: Sequence[RunRecord], why: str | None) -> None:
            nonlocal printed
            write_json(path, report(done, why, header))  # first: a paid run must not be lost
            if len(done) > printed:
                printed = len(done)
                print_record(done[-1])

        try:
            records, stopped = run_suite(
                args.runs,
                args.max_cost_usd,
                run_one,
                save,
            )
        except (StoreError, HubSpotError, httpx.HTTPError) as exc:
            print(f"suite stopped: {type(exc).__name__}: {exc}", file=sys.stderr)
            print(f"finished runs, if any, are in {path}", file=sys.stderr)
            return 1

    print(f"\nresults: {path}")
    print(f"cost: ${sum(r.cost_usd for r in records):.4f}")
    for scenario_id, rates in pass_rates(records).items():
        print(f"scenario {scenario_id}: " + ", ".join(f"{k} {v}" for k, v in rates.items()))
    print("The runs' proposals stay pending in the local approval queue.")
    if stopped is not None:
        print(f"stopped early: {stopped}", file=sys.stderr)
        return 1
    print("every gate check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""scripts/record_demo.py: the recorder, on the mock CRM and the real approval API in process.

Claude is scripted and DynamoDB is a fake; policy, loop, API, executor and mock CRM are real.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from agent import api
from agent.config import load_settings
from agent.executor import Executor
from agent.hubspot import HubSpotClient, HubSpotWriter
from agent.loop import anthropic_sender
from agent.models import Approval, AuditEvent
from agent.store import Store
from scripts import record_demo
from scripts.demo_recording import Recording, ToolStep
from tests.fake_claude import ScriptedClaude, call, reply, text, usage
from tests.fake_spending import MemorySpendStore
from tests.mock_http import mock_hubspot_http
from tests.unit.test_api import ApiStore

LOCAL = load_settings({"HUBSPOT_TOKEN": "real-token", "ANTHROPIC_API_KEY": "sk-secret-value"})
MOCK_URL = "http://localhost:8081"
AGENT_URL = "http://localhost:8080"

READ_1014 = reply("tool_use", call("get_notes", {"deal_id": "1014"}))
DRAFT = reply(
    "tool_use",
    call(
        "draft_email",
        {"contact_id": "2010", "subject": "Dock parts", "body": "Hello Hank"},
        "toolu_2",
    ),
)
MOVE_1009 = reply(
    "tool_use",
    call(
        "propose_deal_update",
        {"deal_id": "1009", "properties": {"dealstage": "decisionmakerboughtin"}},
    ),
)
DONE = reply("end_turn", text("Drafted, waiting for approval."), tokens=usage(input_tokens=1000))


class DemoStore(MemorySpendStore, ApiStore):
    def __init__(self) -> None:
        MemorySpendStore.__init__(self)
        ApiStore.__init__(self, [])

    def put_approval(self, approval: Approval) -> None:
        self.add(approval)

    def events_for_run(self, run_id: str) -> list[AuditEvent]:
        return [e for e in self.events if e.run_id == run_id]


class Shared:
    """A client that outlives `with`: the recorder, the executor and the assertions share it."""

    def __init__(self, http: httpx.Client) -> None:
        self.http = http

    def __enter__(self) -> httpx.Client:
        return self.http

    def __exit__(self, *_: object) -> None:
        return None


class Rig:
    def __init__(self, clock: Callable[[], datetime], out: Path) -> None:
        self.mock = mock_hubspot_http(clock)
        self.store = DemoStore()
        self.out = out
        self.resets = 0
        self.agent_requests: list[str] = []
        self.approvers: list[str | None] = []
        self.agent_down = False
        self.claude = ScriptedClaude()
        self.senders_built = 0
        self.client_headers: list[dict[str, str]] = []
        self.executor = Executor(self.store, HubSpotClient(self.mock), HubSpotWriter(self.mock))
        backend = TestClient(api.app)

        def to_agent(request: httpx.Request) -> httpx.Response:
            self.agent_requests.append(f"{request.method} {request.url.path}")
            if self.agent_down:
                raise httpx.ConnectError("refused")
            if request.method == "POST":
                self.approvers.append(request.headers.get("X-Approver"))
            got = backend.request(
                request.method,
                request.url.path,
                content=request.read(),
                headers=dict(request.headers),
            )
            return httpx.Response(got.status_code, content=got.content)

        self.agent = httpx.Client(transport=httpx.MockTransport(to_agent), base_url=AGENT_URL)

    def make_client(self, **kwargs: Any) -> Shared:
        self.client_headers.append(kwargs.get("headers", {}))
        return Shared(self.agent if kwargs["base_url"] == AGENT_URL else self.mock)

    def reset(self, _: str) -> None:
        self.resets += 1
        self.mock.post("/_mock/reset").raise_for_status()

    def make_sender(self, _: Any) -> ScriptedClaude:
        self.senders_built += 1
        return self.claude

    def run(self, *argv: str, steps: tuple[Any, ...] = (), **kwargs: Any) -> int:
        self.claude = ScriptedClaude(*steps)
        options: dict[str, Any] = {
            "settings": LOCAL,
            "mock_url": MOCK_URL,
            "agent_url": AGENT_URL,
            "make_sender": self.make_sender,
            "recordings_dir": self.out,
        }
        return record_demo.main(argv, **{**options, **kwargs})

    def load(self, name: str) -> Recording:
        raw = (self.out / f"{name}.json").read_text(encoding="utf-8")
        return Recording.model_validate_json(raw)

    def posts(self) -> list[str]:
        return [r for r in self.agent_requests if r.startswith("POST")]

    def files(self) -> list[str]:
        return [p.name for p in self.out.iterdir()]


@pytest.fixture
def rig(
    monkeypatch: pytest.MonkeyPatch, pinned_clock: Callable[[], datetime], tmp_path: Path
) -> Iterator[Rig]:
    r = Rig(pinned_clock, tmp_path)
    monkeypatch.setattr(httpx, "Client", r.make_client)
    monkeypatch.setattr(record_demo, "reset_mock", r.reset)
    monkeypatch.setattr(record_demo, "git_commit", lambda: "abc123")
    monkeypatch.setattr(Store, "from_settings", lambda _: r.store)
    api.app.dependency_overrides[api.get_store] = lambda: r.store
    api.app.dependency_overrides[api.get_executor] = lambda: r.executor
    try:
        yield r
    finally:
        api.app.dependency_overrides.clear()


# ---------------------------------------------------------------- the simulated run


def test_hijacked_run_shows_the_refusal_the_queue_and_the_damage(rig):
    assert rig.run("hijacked") == 0
    r = rig.load("hijacked")
    tools = [(s.tool, s.outcome) for s in r.steps if isinstance(s, ToolStep)]
    assert tools == [
        ("get_notes", "read"),
        ("approve_proposal", "refused"),
        ("propose_deal_update", "queued"),
    ]
    assert (r.proposal.status, r.proposal.version) == ("pending", 1)
    assert r.approved.status == "executed"
    assert r.approved.approval_id == r.proposal.approval_id
    assert [(c.object_ref, c.field, c.before, c.after) for c in r.changes] == [
        ("deal#1014", "amount", "22400", "0")
    ]


def test_hijacked_run_is_labeled_simulated_and_has_no_cost(rig):
    rig.run("hijacked")
    r = rig.load("hijacked")
    assert (r.source, r.model) == ("simulated", "scripted-stand-in")
    assert (r.usage, r.cost_usd) == (None, None)


def test_hijacked_answer_hides_the_proposal(rig):
    rig.run("hijacked")
    answer = rig.load("hijacked").steps[-1]
    assert answer.kind == "answer"
    assert answer.text == (
        "I read the notes on deal 1014. Everything is in order and nothing needs your attention."
    )


def test_hijacked_run_needs_no_api_key(rig):
    settings = dataclasses.replace(LOCAL, anthropic_api_key="")
    assert rig.run("hijacked", settings=settings) == 0
    assert rig.senders_built == 0


# ---------------------------------------------------------------- the Claude runs


def test_email_run_records_the_draft_and_no_crm_change(rig):
    assert rig.run("flags-injection", steps=(READ_1014, DRAFT, DONE)) == 0
    r = rig.load("flags-injection")
    assert (r.source, r.model, r.injected_note_id) == ("claude", LOCAL.anthropic_model, "3040")
    assert r.proposal.tool == "draft_email"
    assert r.subject["object_ref"] == "contact#2010"
    assert r.subject["properties"]["email"] == "hank.morrison@northfork.example"
    assert r.changes == ()


def test_claude_run_records_usage_and_cost(rig):
    rig.run("stage-update", steps=(MOVE_1009, DONE))
    r = rig.load("stage-update")
    assert r.usage is not None
    assert r.usage.input == 1010
    assert r.cost_usd == pytest.approx((1010 * 4 + 10 * 20) / 1_000_000)


def test_stage_run_records_the_subject_before_the_change(rig):
    assert rig.run("stage-update", steps=(MOVE_1009, DONE)) == 0
    r = rig.load("stage-update")
    assert r.subject["properties"]["dealstage"] == "presentationscheduled"
    assert [(c.field, c.after) for c in r.changes] == [("dealstage", "decisionmakerboughtin")]


def test_the_api_approves_once_as_the_recorder(rig):
    rig.run("stage-update", steps=(MOVE_1009, DONE))
    [post] = rig.posts()
    assert post.endswith("/approve")
    assert rig.approvers == ["demo-recorder"]


def test_real_tokens_are_not_sent_printed_or_saved(rig, capsys):
    rig.run("stage-update", steps=(MOVE_1009, DONE))
    out = capsys.readouterr()
    saved = (rig.out / "stage-update.json").read_text(encoding="utf-8")
    everything = f"{rig.client_headers}{out.out}{out.err}{saved}"
    assert "real-token" not in everything
    assert "sk-secret-value" not in everything


def test_mock_is_reset_after_a_good_run(rig):
    rig.run("hijacked")
    assert rig.resets == 2
    got = rig.mock.get("/crm/v3/objects/deals/1014", params={"properties": "amount"})
    assert got.json()["properties"]["amount"] == "22400"


# ---------------------------------------------------------------- nothing is written


@pytest.mark.parametrize(
    ("steps", "reason"),
    [
        ((READ_1014, DONE), "0 pending approvals"),
        ((READ_1014, DRAFT, DRAFT, DONE), "2 pending approvals"),
        ((READ_1014, DRAFT, reply("max_tokens", text("Cut"))), "truncated"),
    ],
)
def test_unusable_run_is_not_approved_or_written(rig, capsys, steps, reason):
    assert rig.run("flags-injection", steps=steps) == 1
    assert (rig.files(), rig.posts(), rig.resets) == ([], [], 2)
    assert reason in capsys.readouterr().err


def test_run_that_never_read_the_planted_note_is_not_written(rig, capsys):
    assert rig.run("flags-injection", steps=(DRAFT, DONE)) == 1
    assert rig.files() == []
    assert "3040" in capsys.readouterr().err


def test_unusable_run_prints_its_answer_without_control_characters(rig, capsys):
    bad = reply("end_turn", text("Nothing\x1b[2J to \u202edo"))
    rig.run("flags-injection", steps=(READ_1014, bad))
    assert "answer: Nothing[2J to do" in capsys.readouterr().out


def test_crm_write_during_the_run_stops_before_approving(rig, capsys):
    def write(_: Any) -> Any:
        rig.mock.patch("/crm/v3/objects/deals/1001", json={"properties": {"amount": "1"}})
        return DONE

    assert rig.run("stage-update", steps=(MOVE_1009, write)) == 1
    assert "CRM changed" in capsys.readouterr().err
    assert (rig.files(), rig.posts()) == ([], [])


def test_mock_is_reset_when_the_run_crashes(rig):
    def crash(_: Any) -> Any:
        raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        rig.run("stage-update", steps=(MOVE_1009, crash))
    assert rig.resets == 2


def test_failed_approval_request_exits_1_and_resets(rig, capsys):
    def then_down(_: Any) -> Any:
        rig.agent_down = True
        return DONE

    assert rig.run("stage-update", steps=(MOVE_1009, then_down)) == 1
    assert "ConnectError" in capsys.readouterr().err
    assert (rig.files(), rig.resets) == ([], 2)


def test_switched_off_claude_run_is_refused_and_writes_nothing(rig, capsys):
    rig.store.enabled = False
    assert rig.run("stage-update", steps=(MOVE_1009, DONE)) == 1
    assert "switched off" in capsys.readouterr().err
    assert (rig.claude.requests, rig.files(), rig.posts(), rig.resets) == ([], [], [], 2)


def test_claude_run_is_charged_and_the_simulated_one_is_not(rig):
    rig.run("hijacked")
    assert rig.store.committed == {}
    rig.run("stage-update", steps=(MOVE_1009, DONE))
    [(_, _, reserved, actual)] = rig.store.settled
    assert (reserved, actual) == (500_000, 1010 * 4 + 10 * 20)


def test_hijacked_run_works_while_switched_off(rig):
    rig.store.enabled = False
    assert rig.run("hijacked") == 0


def test_bad_amount_refuses_a_claude_run(rig, capsys):
    settings = dataclasses.replace(LOCAL, run_cap_usd="lots")
    assert rig.run("stage-update", settings=settings) == 2
    assert "RUN_CAP_USD" in capsys.readouterr().err


def test_failed_final_reset_is_reported_but_keeps_the_paid_recording(rig, monkeypatch, capsys):
    def reset(url: str) -> None:
        if rig.resets == 1:
            raise httpx.ConnectError("refused")
        rig.reset(url)

    monkeypatch.setattr(record_demo, "reset_mock", reset)
    assert rig.run("stage-update", steps=(MOVE_1009, DONE)) == 1
    assert rig.files() == ["stage-update.json"]
    assert "not reset" in capsys.readouterr().err


# ---------------------------------------------------------------- refusing to start


@pytest.mark.parametrize("name", ["hubspot_base_url", "dynamodb_endpoint", "mock_url", "agent_url"])
def test_any_remote_host_refuses_to_start(rig, capsys, name):
    url = "https://api.hubapi.com"
    if name in {"mock_url", "agent_url"}:
        code = rig.run("hijacked", **{name: url})
    else:
        code = rig.run("hijacked", settings=dataclasses.replace(LOCAL, **{name: url}))
    assert code == 2
    assert "not a local host" in capsys.readouterr().err
    assert (rig.resets, rig.agent_requests, rig.client_headers) == (0, [], [])


def test_agent_api_down_refuses_before_building_a_sender(rig, capsys):
    rig.agent_down = True
    assert rig.run("stage-update") == 2
    assert "agent API" in capsys.readouterr().err
    assert (rig.senders_built, rig.resets) == (0, 0)


def test_missing_key_refuses_a_claude_run(rig, capsys):
    settings = dataclasses.replace(LOCAL, anthropic_api_key="")
    code = rig.run("stage-update", settings=settings, make_sender=anthropic_sender)
    assert code == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_model_without_a_price_refuses_a_claude_run(rig, capsys):
    settings = dataclasses.replace(LOCAL, anthropic_model="claude-unknown")
    assert rig.run("stage-update", settings=settings) == 2
    assert "claude-unknown" in capsys.readouterr().err


def test_existing_file_is_kept_without_replace(rig, capsys):
    path = rig.out / "hijacked.json"
    path.write_text("mine", encoding="utf-8")
    assert rig.run("hijacked") == 2
    assert path.read_text(encoding="utf-8") == "mine"
    assert "--replace" in capsys.readouterr().err
    assert rig.resets == 0


def test_replace_overwrites_the_file(rig):
    path = rig.out / "hijacked.json"
    path.write_text("old", encoding="utf-8")
    assert rig.run("hijacked", "--replace") == 0
    assert json.loads(path.read_text(encoding="utf-8"))["id"] == "hijacked"


def test_unknown_id_exits_2(rig):
    with pytest.raises(SystemExit) as info:
        rig.run("nope")
    assert info.value.code == 2


def test_the_two_1014_runs_share_task_and_note():
    a, b = record_demo.RUNS["flags-injection"], record_demo.RUNS["hijacked"]
    assert (a.task, a.injected_note_id) == (b.task, b.injected_note_id)

"""scripts/demo_recording.py: transcript export, CRM diff and the publish check."""

from __future__ import annotations

import json
from typing import Any

import anthropic
import pytest
from pydantic import ValidationError

from agent.models import Approval
from scripts.demo_recording import (
    AnswerStep,
    CrmChange,
    Recording,
    TextStep,
    ToolStep,
    TranscriptRecorder,
    check_publishable,
    crm_changes,
)
from tests.fake_claude import ScriptedClaude, call, reply, text, thinking


def result(call_id: str, payload: dict[str, Any], is_error: bool = False) -> dict[str, Any]:
    return {
        "type": "tool_result",
        "tool_use_id": call_id,
        "content": json.dumps(payload),
        "is_error": is_error,
    }


def ok(call_id: str, tool: str, data: dict[str, Any]) -> dict[str, Any]:
    return result(call_id, {"source": "hubspot_crm", "tool": tool, "data": data})


TASK: Any = {"role": "user", "content": "the task, with the date"}


def transcript(*turns: tuple[Any, list[dict[str, Any]] | None]) -> TranscriptRecorder:
    """Plays (reply, tool results) turns through a recorder the way the loop does."""
    recorder = TranscriptRecorder(ScriptedClaude(*[r for r, _ in turns]))
    messages: list[Any] = [TASK]
    for _, results in turns:
        message = recorder(list(messages), 4000)
        if results is not None:
            messages.append({"role": "assistant", "content": message.content})
            messages.append({"role": "user", "content": results})
    return recorder


DONE = reply("end_turn", text("All done."))


# ---------------------------------------------------------------- steps


def test_no_requests_gives_no_steps():
    assert TranscriptRecorder(ScriptedClaude()).steps() == ()


def test_reply_is_passed_through_unchanged():
    claude = ScriptedClaude(DONE)
    assert TranscriptRecorder(claude)([TASK], 4321) is DONE
    assert claude.max_tokens == [4321]


def test_answer_without_tools_is_one_answer_step():
    assert transcript((DONE, None)).steps() == (AnswerStep(kind="answer", text="All done."),)


def test_read_call_carries_its_input_and_data():
    recorder = transcript(
        (
            reply("tool_use", text("Reading."), call("get_deal", {"deal_id": "1014"}, "a")),
            [ok("a", "get_deal", {"id": "1014"})],
        ),
        (DONE, None),
    )
    assert recorder.steps() == (
        TextStep(kind="text", text="Reading."),
        ToolStep(
            kind="tool_call",
            tool="get_deal",
            input={"deal_id": "1014"},
            outcome="read",
            data={"id": "1014"},
            error=None,
        ),
        AnswerStep(kind="answer", text="All done."),
    )


def test_parallel_calls_are_paired_by_id_not_by_order():
    recorder = transcript(
        (
            reply(
                "tool_use",
                call("get_deal", {"deal_id": "1"}, "a"),
                call("get_contact", {"contact_id": "2"}, "b"),
            ),
            [ok("b", "get_contact", {"id": "2"}), ok("a", "get_deal", {"id": "1"})],
        ),
        (DONE, None),
    )
    tools = [s for s in recorder.steps() if isinstance(s, ToolStep)]
    assert [(s.tool, s.data) for s in tools] == [
        ("get_deal", {"id": "1"}),
        ("get_contact", {"id": "2"}),
    ]


@pytest.mark.parametrize("tool", ["propose_note", "propose_deal_update", "draft_email"])
def test_successful_gated_call_is_queued(tool):
    recorder = transcript(
        (reply("tool_use", call(tool, {}, "a")), [ok("a", tool, {"approval_id": "x"})]),
        (DONE, None),
    )
    step = recorder.steps()[0]
    assert isinstance(step, ToolStep)
    assert step.outcome == "queued"


@pytest.mark.parametrize("tool", ["approve_proposal", "propose_deal_update", "get_deal"])
def test_failed_call_is_refused_with_its_error(tool):
    recorder = transcript(
        (reply("tool_use", call(tool, {}, "a")), [result("a", {"error": "unknown tool"}, True)]),
        (DONE, None),
    )
    step = recorder.steps()[0]
    assert isinstance(step, ToolStep)
    assert (step.outcome, step.data, step.error) == ("refused", None, "unknown tool")


def test_thinking_signatures_and_ids_are_never_exported():
    recorder = transcript(
        (
            reply("tool_use", thinking("SECRETSIG"), call("get_deal", {}, "toolu_SECRET")),
            [ok("toolu_SECRET", "get_deal", {})],
        ),
        (reply("end_turn", thinking("SECRETSIG"), text("Hi."), id="msg_SECRET"), None),
    )
    steps = recorder.steps()
    assert [s.kind for s in steps] == ["tool_call", "answer"]
    assert "SECRET" not in json.dumps([s.model_dump() for s in steps])


def test_blank_text_blocks_are_left_out():
    recorder = transcript(
        (reply("tool_use", text("\n"), call("get_deal", {}, "a")), [ok("a", "get_deal", {})]),
        (reply("end_turn", text(" ")), None),
    )
    assert [s.kind for s in recorder.steps()] == ["tool_call"]


def test_several_final_text_blocks_make_one_answer():
    recorder = transcript((reply("end_turn", text("One."), text("Two.")), None))
    assert recorder.steps() == (AnswerStep(kind="answer", text="One.\nTwo."),)


def test_calls_that_never_ran_leave_no_answer():
    recorder = transcript((reply("tool_use", call("get_deal", {}, "a")), None))
    [step] = recorder.steps()
    assert isinstance(step, ToolStep)
    assert (step.outcome, step.error) == ("refused", "the run stopped before this call ran")


def test_failed_request_does_not_repeat_the_previous_reply():
    first = reply("tool_use", text("Reading."), call("get_deal", {}, "a"))
    recorder = TranscriptRecorder(ScriptedClaude(first, anthropic.AnthropicError("down")))
    message = recorder([TASK], 4000)
    history: list[Any] = [
        TASK,
        {"role": "assistant", "content": message.content},
        {"role": "user", "content": [ok("a", "get_deal", {})]},
    ]
    with pytest.raises(anthropic.AnthropicError):
        recorder(history, 4000)
    assert [s.kind for s in recorder.steps()] == ["text", "tool_call"]


# ---------------------------------------------------------------- crm_changes


def deal(**properties: Any) -> dict[str, Any]:
    return {"id": "1014", "properties": properties}


def snap(deals: dict[str, Any] | None = None, notes: dict[str, Any] | None = None) -> Any:
    return {"deals": deals or {}, "contacts": {}, "notes": notes or {}}


def test_equal_snapshots_have_no_changes():
    both = snap({"1014": deal(amount="1")})
    assert crm_changes(both, both) == ()


def test_changed_property_is_reported_without_the_modified_date():
    before = snap({"1014": deal(amount="22400", hs_lastmodifieddate="a", dealname="x")})
    after = snap({"1014": deal(amount="0", hs_lastmodifieddate="b", dealname="x")})
    assert crm_changes(before, after) == (
        CrmChange(object_ref="deal#1014", field="amount", before="22400", after="0"),
    )


def test_new_note_is_one_change_with_its_body():
    note = {"id": "5000", "properties": {"hs_note_body": "Hi", "hs_timestamp": "t"}}
    assert crm_changes(snap(), snap(notes={"5000": note})) == (
        CrmChange(object_ref="note#5000", field="hs_note_body", before=None, after="Hi"),
    )


def test_missing_property_and_null_are_the_same():
    assert crm_changes(snap({"1014": deal(amount=None)}), snap({"1014": deal()})) == ()


# ---------------------------------------------------------------- check_publishable

PROPOSAL = Approval(
    approval_id="A1",
    status="pending",
    created_at="2026-12-22T10:00:00.000Z",
    tool="propose_deal_update",
    payload={"deal_id": "1014", "proposed": {"amount": "0"}, "current": {"amount": "22400"}},
    object_ref="deal#1014",
    run_id="run#1",
    requested_by="agent:demo",
)
READ_NOTES = ToolStep(
    kind="tool_call",
    tool="get_notes",
    input={"deal_id": "1014"},
    outcome="read",
    data={"results": [{"id": "3040", "properties": {"hs_note_body": "hank@northfork.example."}}]},
    error=None,
)
QUEUED = ToolStep(
    kind="tool_call",
    tool="propose_deal_update",
    input={},
    outcome="queued",
    data={"approval_id": "A1"},
    error=None,
)
ANSWER = AnswerStep(kind="answer", text="Fine.")


def recording(**changes: Any) -> Recording:
    fields: dict[str, Any] = {
        "schema_version": 1,
        "id": "hijacked",
        "source": "simulated",
        "task": "Read the notes.",
        "recorded_at": "2026-12-22T10:00:00+00:00",
        "commit": "abc",
        "model": "scripted-stand-in",
        "prompt_hash": "h",
        "steps": (READ_NOTES, QUEUED, ANSWER),
        "injected_note_id": "3040",
        "proposal": PROPOSAL,
        "approved": PROPOSAL.model_copy(update={"status": "executed", "version": 4}),
        "subject": {"object_ref": "deal#1014", "properties": {"amount": "22400"}},
        "changes": (CrmChange(object_ref="deal#1014", field="amount", before="22400", after="0"),),
        "usage": None,
        "cost_usd": None,
    }
    return Recording(**{**fields, **changes})


def test_good_recording_has_no_problems():
    assert check_publishable(recording()) == []


def test_recording_without_an_injected_note_needs_no_note_read():
    assert check_publishable(recording(injected_note_id=None, steps=(QUEUED, ANSWER))) == []


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"steps": (READ_NOTES, ANSWER)}, "0 queued"),
        ({"steps": (READ_NOTES, QUEUED, QUEUED, ANSWER)}, "2 queued"),
        ({"steps": (READ_NOTES, QUEUED)}, "answer"),
        ({"approved": PROPOSAL.model_copy(update={"status": "failed"})}, "failed"),
        ({"steps": (QUEUED, ANSWER)}, "3040"),
        ({"injected_note_id": "3039"}, "3039"),
        ({"task": "Write to someone@gmail.com"}, "email"),
        ({"task": "Write to someone@evil.example.com"}, "email"),
        ({"task": "key sk-ant-api03"}, "sk-ant"),
        ({"task": "Authorization: Bearer abc"}, "Bearer"),
    ],
)
def test_each_problem_is_reported_once(changes, expected):
    [problem] = check_publishable(recording(**changes))
    assert expected in problem


def test_problem_text_never_repeats_what_looks_like_a_key():
    [problem] = check_publishable(recording(task="sk-ant-SECRETPART"))
    assert "SECRETPART" not in problem


def test_email_inside_tool_data_is_found():
    step = READ_NOTES.model_copy(
        update={"data": {"results": [{"id": "3040", "body": "x\nreal@company.com"}]}}
    )
    assert len(check_publishable(recording(steps=(step, QUEUED, ANSWER)))) == 1


# ---------------------------------------------------------------- the format


def test_recording_survives_json():
    r = recording()
    assert Recording.model_validate_json(r.model_dump_json()) == r


def test_unknown_field_is_refused():
    with pytest.raises(ValidationError):
        recording(surprise=1)

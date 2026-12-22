"""agent/prompt.py: tool definitions mirror policy.TOOLS and the cached prefix is stable."""

import re
from datetime import date

import pytest

from agent import prompt
from agent.policy import TOOLS


def test_definitions_match_policy_tools_exactly_and_in_order():
    assert prompt.tool_definitions() == [
        {
            "name": name,
            "description": spec.description,
            "input_schema": spec.input_model.model_json_schema(),
        }
        for name, spec in TOOLS.items()
    ]


def test_definitions_and_hash_are_identical_between_calls():
    assert prompt.tool_definitions() == prompt.tool_definitions()
    assert prompt.prompt_hash() == prompt.prompt_hash()


def test_hash_changes_with_the_prompt(monkeypatch):
    before = prompt.prompt_hash()
    monkeypatch.setattr(prompt, "SYSTEM_PROMPT", prompt.SYSTEM_PROMPT + "x")
    assert prompt.prompt_hash() != before


def test_every_input_schema_is_an_object_that_forbids_extra_keys():
    for tool in prompt.tool_definitions():
        schema: dict[str, object] = dict(tool["input_schema"])
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False


def test_system_prompt_has_no_date_or_record_id():
    assert not re.search(r"\d{4}", prompt.SYSTEM_PROMPT)


def test_first_message_carries_the_date_and_the_task():
    message = prompt.first_message("Summarize deal 1006", date(2026, 12, 21))
    assert "2026-12-21" in message
    assert message.endswith("Summarize deal 1006")


@pytest.mark.parametrize(
    ("tool", "phrase"),
    [
        ("get_notes", "exactly one of `deal_id` and `contact_id`"),
        ("propose_note", "at least one of `deal_id` and `contact_id`"),
        ("propose_deal_update", "never send null"),
        ("propose_deal_update", "plain decimal string"),
        ("propose_deal_update", "`YYYY-MM-DD`"),
    ],
)
def test_descriptions_state_rules_the_schema_cannot(tool, phrase):
    assert phrase in TOOLS[tool].description

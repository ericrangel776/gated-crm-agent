"""Week 2 model contract: executing status, reason/result fields, decision input."""

import pytest
from pydantic import ValidationError

from agent.models import Approval, AuditEvent, DecisionInput
from agent.store import Store, _serialize


def _approval(**overrides: object) -> Approval:
    base: dict[str, object] = {
        "approval_id": "01JFAKEAPPROVAL0000000000",
        "status": "pending",
        "created_at": "2026-12-21T15:04:05.123Z",
        "tool": "propose_note",
        "payload": {"body": "hi", "deal_id": "1001"},
        "object_ref": "deal#1001",
        "run_id": "run-1",
        "requested_by": "agent",
    }
    base.update(overrides)
    return Approval.model_validate(base)


def test_executing_is_a_valid_status():
    assert _approval(status="executing").status == "executing"


def test_unknown_status_still_rejected():
    with pytest.raises(ValidationError):
        _approval(status="sent")


def test_week1_items_without_new_fields_still_load():
    a = _approval()
    assert a.reason is None
    assert a.result is None


def test_reason_and_result_round_trip_through_store_item():
    a = _approval(
        status="executed",
        reason=None,
        result={"note_id": "4001", "written": {"amount": "9100.50"}},
        version=4,
    )
    item = _serialize(a.model_dump())
    assert Store._approval(item) == a


def test_failed_reason_round_trips():
    a = _approval(status="failed", reason="stale: deal changed since proposal", version=3)
    assert Store._approval(_serialize(a.model_dump())) == a


def test_write_failed_event_type():
    e = AuditEvent(
        run_id="run-1",
        sk="2026-12-21T15:04:05.123Z#01J",
        event_type="write_failed",
        actor="eric",
        approval_id="01JFAKEAPPROVAL0000000000",
    )
    assert e.event_type == "write_failed"


class TestDecisionInput:
    def test_minimal(self):
        d = DecisionInput.model_validate({"expected_version": 1})
        assert d.expected_version == 1
        assert d.reason is None

    def test_reason_is_stripped(self):
        d = DecisionInput.model_validate({"expected_version": 2, "reason": "  dup note  "})
        assert d.reason == "dup note"

    def test_blank_reason_becomes_none(self):
        assert DecisionInput.model_validate({"expected_version": 1, "reason": "   "}).reason is None

    def test_reason_max_500(self):
        DecisionInput.model_validate({"expected_version": 1, "reason": "x" * 500})
        with pytest.raises(ValidationError):
            DecisionInput.model_validate({"expected_version": 1, "reason": "x" * 501})

    @pytest.mark.parametrize("version", [0, -1, "1", 1.0, True, None])
    def test_expected_version_must_be_positive_int(self, version: object):
        with pytest.raises(ValidationError):
            DecisionInput.model_validate({"expected_version": version})

    def test_expected_version_required(self):
        with pytest.raises(ValidationError):
            DecisionInput.model_validate({})

    def test_extra_keys_forbidden(self):
        # decided_by comes from the X-Approver header, never from the body.
        with pytest.raises(ValidationError):
            DecisionInput.model_validate({"expected_version": 1, "decided_by": "mallory"})

    def test_reason_must_be_string(self):
        with pytest.raises(ValidationError):
            DecisionInput.model_validate({"expected_version": 1, "reason": 5})

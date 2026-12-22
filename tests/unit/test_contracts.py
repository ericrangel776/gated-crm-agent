"""Shared contracts: settings, ids, models."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from agent.config import load_settings
from agent.ids import CROCKFORD, new_ulid, utc_iso
from agent.models import Approval, AuditEvent

NOW = datetime(2026, 12, 21, 15, 4, 5, 123456, tzinfo=UTC)


def test_settings_defaults_match_seed_script():
    s = load_settings({})
    assert s.hubspot_base_url == "http://localhost:8081"
    assert s.hubspot_token == ""
    assert s.approvals_table == "approvals"
    assert s.audit_table == "audit_log"


def test_settings_repr_hides_token():
    s = load_settings({"HUBSPOT_TOKEN": "pat-secret-value"})
    assert "pat-secret-value" not in repr(s)


def test_settings_anthropic_defaults_need_no_key():
    s = load_settings({})
    assert s.anthropic_api_key == ""
    assert s.anthropic_model == "claude-opus-5-6"


def test_settings_reads_anthropic_values_and_hides_the_key():
    s = load_settings({"ANTHROPIC_API_KEY": "sk-secret-value", "ANTHROPIC_MODEL": "other-model"})
    assert s.anthropic_api_key == "sk-secret-value"
    assert s.anthropic_model == "other-model"
    assert "sk-secret-value" not in repr(s)


@pytest.mark.parametrize("event_type", ["run_started", "run_finished"])
def test_audit_event_accepts_run_events(event_type):
    event = AuditEvent(run_id="run#1", sk="t#1", event_type=event_type, actor="agent:cli")
    assert event.event_type == event_type


def test_ulid_is_26_crockford_chars():
    ulid = new_ulid(NOW)
    assert len(ulid) == 26
    assert set(ulid) <= set(CROCKFORD)


def test_ulid_sorts_by_time():
    earlier = new_ulid(datetime(2026, 1, 1, tzinfo=UTC), rand=(1 << 80) - 1)
    later = new_ulid(datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=UTC), rand=0)
    assert earlier < later


def test_ulid_is_deterministic_for_fixed_inputs():
    assert new_ulid(NOW, rand=0) == new_ulid(NOW, rand=0)
    assert new_ulid(NOW, rand=0) != new_ulid(NOW, rand=1)


def test_ulid_rejects_naive_datetime_and_oversized_rand():
    with pytest.raises(ValueError):
        new_ulid(datetime(2026, 1, 1))
    with pytest.raises(ValueError):
        new_ulid(NOW, rand=1 << 80)


def test_utc_iso_has_millis_and_z():
    assert utc_iso(NOW) == "2026-12-21T15:04:05.123Z"


def test_approval_rejects_unknown_status_and_extra_keys():
    base = {
        "approval_id": "01J",
        "status": "pending",
        "created_at": "2026-12-21T15:04:05.123Z",
        "tool": "propose_note",
        "payload": {},
        "run_id": "run#1",
        "requested_by": "agent",
    }
    assert Approval(**base).version == 1
    with pytest.raises(ValidationError):
        Approval(**{**base, "status": "auto_approved"})
    with pytest.raises(ValidationError):
        Approval(**{**base, "tier": "read"})


def test_audit_event_sk_format():
    assert AuditEvent.make_sk("2026-12-21T15:04:05.123Z", "01J") == "2026-12-21T15:04:05.123Z#01J"

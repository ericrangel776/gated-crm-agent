"""CrmStore read/write behavior."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from mock_hubspot.store import (
    DEFAULT_FIXTURE,
    CrmStore,
    CrmValidationError,
    UnknownObjectError,
    format_ts,
)
from tests.conftest import PINNED_NOW


class SteppingClock:
    """Returns PINNED_NOW, then later instants once advanced."""

    def __init__(self):
        self.now = PINNED_NOW

    def __call__(self):
        return self.now


def test_format_ts_uses_milliseconds_and_z():
    dt = datetime(2026, 12, 1, 12, 0, 0, 123456, tzinfo=UTC)
    assert format_ts(dt) == "2026-12-01T12:00:00.123Z"


def test_list_is_ordered_by_numeric_id(store):
    store.create("notes", {"hs_note_body": "x"}, [])
    ids = [int(n.id) for n in store.list("notes")]
    assert ids == sorted(ids)


def test_list_orders_numerically_not_lexically(store):
    note = store.objects["notes"].pop("3001")
    note.id = "999"
    store.objects["notes"]["999"] = note
    assert store.list("notes")[0].id == "999"


def test_get_unknown_id_raises_unknown_object_error(store):
    with pytest.raises(UnknownObjectError):
        store.get("deals", "9999")


def test_get_unknown_type_raises_unknown_object_error(store):
    with pytest.raises(UnknownObjectError):
        store.get("tickets", "1001")


def test_update_merges_properties_and_keeps_others(store):
    deal = store.update("deals", "1001", {"amount": "9000"})
    assert deal.properties["amount"] == "9000"
    assert deal.properties["dealname"] == "Harborpoint - Dock Safety Gear Restock"


def test_update_bumps_deal_modified_timestamps():
    clock = SteppingClock()
    store = CrmStore(DEFAULT_FIXTURE, clock=clock)
    clock.now = PINNED_NOW + timedelta(hours=1)
    deal = store.update("deals", "1001", {"amount": "9000"})
    assert deal.updated_at == clock.now
    assert deal.properties["hs_lastmodifieddate"] == format_ts(clock.now)


def test_update_bumps_contact_lastmodifieddate():
    clock = SteppingClock()
    store = CrmStore(DEFAULT_FIXTURE, clock=clock)
    clock.now = PINNED_NOW + timedelta(hours=1)
    contact = store.update("contacts", "2001", {"jobtitle": "COO"})
    assert contact.properties["lastmodifieddate"] == format_ts(clock.now)


def test_update_unknown_property_raises_and_leaves_object_unchanged(store):
    before = deepcopy(store.get("deals", "1001"))
    with pytest.raises(CrmValidationError):
        store.update("deals", "1001", {"amount": "1", "not_a_property": "x"})
    assert store.get("deals", "1001") == before


def test_update_unknown_object_raises_unknown_object_error(store):
    with pytest.raises(UnknownObjectError):
        store.update("deals", "9999", {"amount": "1"})


def test_create_assigns_next_numeric_id(store):
    note = store.create("notes", {"hs_note_body": "Follow-up call"}, [])
    assert note.id == "3041"
    assert note.properties["hs_object_id"] == "3041"
    assert note.properties["hs_createdate"] == format_ts(PINNED_NOW)
    assert note.properties["hs_timestamp"] == format_ts(PINNED_NOW)


def test_create_links_associations_both_ways(store):
    note = store.create(
        "notes", {"hs_note_body": "Call"}, [("deals", "1001"), ("contacts", "2001")]
    )
    assert note.associations == {"deals": ["1001"], "contacts": ["2001"]}
    assert note.id in store.get("deals", "1001").associations["notes"]
    assert note.id in store.get("contacts", "2001").associations["notes"]


def test_create_with_missing_association_target_stores_nothing(store):
    deal_notes_before = list(store.get("deals", "1001").associations["notes"])
    with pytest.raises(CrmValidationError):
        store.create("notes", {"hs_note_body": "x"}, [("deals", "1001"), ("deals", "9999")])
    assert len(store.list("notes")) == 40
    assert store.get("deals", "1001").associations["notes"] == deal_notes_before


def test_create_with_unknown_property_raises(store):
    with pytest.raises(CrmValidationError):
        store.create("notes", {"bogus": "x"}, [])
    assert len(store.list("notes")) == 40


def test_reset_restores_fixture_after_writes(store, pinned_clock):
    fresh = CrmStore(DEFAULT_FIXTURE, clock=pinned_clock)
    store.update("deals", "1001", {"amount": "1"})
    store.create("notes", {"hs_note_body": "x"}, [("deals", "1001")])
    store.reset()
    assert store.objects == fresh.objects

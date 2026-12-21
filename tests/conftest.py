"""Shared fixtures: a pinned clock so fixture-relative dates are deterministic."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from mock_hubspot.store import DEFAULT_FIXTURE, CrmStore

PINNED_NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


@pytest.fixture
def pinned_clock() -> Callable[[], datetime]:
    return lambda: PINNED_NOW


@pytest.fixture
def store(pinned_clock: Callable[[], datetime]) -> CrmStore:
    return CrmStore(DEFAULT_FIXTURE, clock=pinned_clock)

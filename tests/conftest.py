"""Shared fixtures: a pinned clock so fixture-relative dates are deterministic."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from mock_hubspot.app import create_app
from mock_hubspot.store import DEFAULT_FIXTURE, CrmStore

PINNED_NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


@pytest.fixture
def pinned_clock() -> Callable[[], datetime]:
    return lambda: PINNED_NOW


@pytest.fixture
def store(pinned_clock: Callable[[], datetime]) -> CrmStore:
    return CrmStore(DEFAULT_FIXTURE, clock=pinned_clock)


@pytest.fixture
def client(pinned_clock: Callable[[], datetime]) -> TestClient:
    """Mock HubSpot over HTTP with fresh state and a valid bearer token."""
    return TestClient(
        create_app(DEFAULT_FIXTURE, clock=pinned_clock),
        headers={"Authorization": "Bearer test-token"},
    )

"""Exceptions shared across the agent modules."""

from __future__ import annotations


class ConfigError(Exception):
    """A required setting is missing or invalid."""


class HubSpotError(Exception):
    """A HubSpot call failed. `status` is 0 for transport errors (no HTTP response).

    `may_have_written` is True when a write request may have taken effect even though it
    failed for us: a timeout after sending, a 5xx, or a 2xx we could not read.
    """

    def __init__(
        self, status: int, category: str, message: str, *, may_have_written: bool = False
    ) -> None:
        super().__init__(f"HubSpot {status} {category}: {message}")
        self.status = status
        self.category = category
        self.message = message
        self.may_have_written = may_have_written


class NotFoundError(HubSpotError):
    """HubSpot returned 404 for the object."""


class StoreError(Exception):
    """A DynamoDB call failed."""


class ConflictError(StoreError):
    """A conditional write failed because the item already exists or changed."""

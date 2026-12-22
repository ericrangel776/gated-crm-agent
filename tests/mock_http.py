"""The mock HubSpot app behind a real `httpx.Client`, in process and with no network.

Starlette's TestClient is an `httpx2` client once httpx2 is installed (the anthropic SDK
needs it), while agent/hubspot.py uses `httpx`. This keeps the code under test on the HTTP
library it uses in production.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import httpx
from fastapi.testclient import TestClient

from mock_hubspot.app import create_app
from mock_hubspot.store import DEFAULT_FIXTURE


def mock_hubspot_http(clock: Callable[[], datetime], token: str | None = "test") -> httpx.Client:
    """A client on a fresh mock app. `token=None` sends no Authorization header."""
    backend = TestClient(create_app(DEFAULT_FIXTURE, clock=clock), base_url="http://testserver")

    def forward(request: httpx.Request) -> httpx.Response:
        reply = backend.request(
            request.method,
            str(request.url),
            content=request.read(),
            headers=dict(request.headers),
        )
        return httpx.Response(reply.status_code, headers=dict(reply.headers), content=reply.content)

    return httpx.Client(
        transport=httpx.MockTransport(forward),
        base_url="http://testserver",
        headers={} if token is None else {"Authorization": f"Bearer {token}"},
    )

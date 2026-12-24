"""Regression tests for the week 2 verifier pass (F1-F7, F9 in docs/notes/CURRENT.md)."""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agent import api
from agent.errors import HubSpotError, StoreError
from agent.executor import Executor
from agent.hubspot import HubSpotClient, HubSpotWriter, ObjectType
from agent.models import Approval, DraftEmailInput, ProposeNoteInput
from agent.policy import Policy
from agent.store import Store, _serialize
from tests.unit.test_api import AID, ApiStore, pending
from tests.unit.test_executor import NOW, FakeReader, FakeStore, FakeWriter, Rig, deal, note

Handler = Callable[[httpx.Request], httpx.Response]
CHECK_FIRST = "may have been written: check HubSpot before proposing again"


def http(handler: Handler) -> httpx.Client:
    return httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url="http://hubspot.test",
        headers={"Authorization": "Bearer t"},
    )


def raising(exc: Exception) -> Handler:
    def handler(_: httpx.Request) -> httpx.Response:
        raise exc

    return handler


def bad_gzip(_: httpx.Request) -> httpx.Response:
    # A stream, so decoding happens in the client's read, as it does on a real socket.
    return httpx.Response(
        201, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"not gzip")
    )


def run_note(handler: Handler) -> tuple[Approval, FakeStore]:
    store = FakeStore([])
    client = http(handler)
    ex = Executor(store, HubSpotClient(client), HubSpotWriter(client), clock=lambda: NOW)
    return ex.run(store.add(note()), "eric"), store


@pytest.fixture
def rig() -> Rig:
    return Rig()


# F1: every failure after `executing` is recorded ------------------------------

UNUSUAL_FAILURES: dict[str, Handler] = {
    "bad gzip": bad_gzip,
    "redirects": raising(httpx.TooManyRedirects("loop")),
    "invalid url": raising(httpx.InvalidURL("bad")),
    "stream consumed": raising(httpx.StreamConsumed()),
    "deep json": lambda _: httpx.Response(201, content=b"[" * 200_000),
    "bad charset": lambda _: httpx.Response(
        201, headers={"content-type": "text/plain; charset=hex"}, content=b"zz"
    ),
}


@pytest.mark.parametrize("handler", UNUSUAL_FAILURES.values(), ids=UNUSUAL_FAILURES.keys())
def test_unusual_http_failure_marks_failed_and_is_audited(handler: Handler) -> None:
    done, store = run_note(handler)
    assert done.status == "failed"
    assert [e.event_type for e in store.events] == ["write_failed"]


@pytest.mark.parametrize("exc", [httpx.DecodingError("x"), httpx.TooManyRedirects("x")])
def test_reader_maps_every_request_error_to_hubspot_error(exc: Exception) -> None:
    with pytest.raises(HubSpotError) as info:
        HubSpotClient(http(raising(exc))).get_object("deals", "1")
    assert info.value.category == "NETWORK"


def test_unexpected_writer_exception_is_recorded_without_its_text(rig: Rig) -> None:
    rig.writer.error = RuntimeError("SECRET detail")
    done = rig.executor.run(rig.store.add(note()), "eric")
    assert done.status == "failed"
    assert done.reason is not None and CHECK_FIRST in done.reason
    assert [e.event_type for e in rig.store.events] == ["write_failed"]
    assert "SECRET" not in repr(done) + repr(rig.store.events)


# F2: a write attempt is audited even if the status update fails ---------------


def test_failed_write_is_audited_when_mark_failed_fails(rig: Rig) -> None:
    rig.writer.error = HubSpotError(400, "VALIDATION_ERROR", "x")
    rig.store.fail_on["mark_failed"] = StoreError("down")
    with pytest.raises(StoreError):
        rig.executor.run(rig.store.add(note()), "eric")
    assert [e.event_type for e in rig.store.events] == ["write_failed"]
    assert rig.store.events[0].detail["status_update_failed"] is True


@pytest.mark.parametrize("also_failing", [[], ["mark_executed"]])
def test_note_id_is_logged_when_the_audit_fails(
    rig: Rig, caplog: pytest.LogCaptureFixture, also_failing: list[str]
) -> None:
    for op in ["append_event", *also_failing]:
        rig.store.fail_on[op] = StoreError("down")
    with caplog.at_level(logging.ERROR), pytest.raises(StoreError):
        rig.executor.run(rig.store.add(note()), "eric")
    assert "4001" in caplog.text
    assert AID in caplog.text


# F3: "may have been written" differs from "nothing was written" ----------------

AMBIGUOUS: dict[str, Handler] = {
    "read timeout": raising(httpx.ReadTimeout("x")),
    "connection dropped": raising(httpx.RemoteProtocolError("x")),
    "bad gzip": bad_gzip,
    "2xx not json": lambda _: httpx.Response(201, text="ok"),
    "2xx without id": lambda _: httpx.Response(201, json={}),
    "gateway timeout": lambda _: httpx.Response(504, text="x"),
}
NOT_WRITTEN: dict[str, Handler] = {
    "refused": raising(httpx.ConnectError("x")),
    "connect timeout": raising(httpx.ConnectTimeout("x")),
    "pool timeout": raising(httpx.PoolTimeout("x")),
    "rejected": lambda _: httpx.Response(400, json={"category": "VALIDATION_ERROR"}),
}


@pytest.mark.parametrize("handler", AMBIGUOUS.values(), ids=AMBIGUOUS.keys())
def test_ambiguous_write_tells_the_human_to_check_hubspot(handler: Handler) -> None:
    done, store = run_note(handler)
    assert done.status == "failed"
    assert done.reason is not None and CHECK_FIRST in done.reason
    assert done.result is not None and done.result["may_have_written"] is True
    assert store.events[0].detail["result"]["may_have_written"] is True


@pytest.mark.parametrize("handler", NOT_WRITTEN.values(), ids=NOT_WRITTEN.keys())
def test_definite_failure_does_not_claim_a_possible_write(handler: Handler) -> None:
    done, _ = run_note(handler)
    assert done.status == "failed"
    assert done.reason is not None and CHECK_FIRST not in done.reason
    assert done.result is not None and "may_have_written" not in done.result


def test_timeout_on_the_stale_check_does_not_claim_a_possible_write() -> None:
    store = FakeStore([])
    client = http(raising(httpx.ReadTimeout("x")))
    ex = Executor(store, HubSpotClient(client), HubSpotWriter(client), clock=lambda: NOW)
    done = ex.run(store.add(deal()), "eric")
    assert done.reason == "hubspot: NETWORK"


# F4: one malformed row does not take the queue down ---------------------------


class QueryClient:
    """Serves `items` one page at a time, honouring Limit and ExclusiveStartKey."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = items

    def query(self, **kw: Any) -> dict[str, Any]:
        start = int(kw.get("ExclusiveStartKey", {"n": {"N": "0"}})["n"]["N"])
        end = start + kw["Limit"]
        page: dict[str, Any] = {"Items": self.items[start:end]}
        if end < len(self.items):
            page["LastEvaluatedKey"] = {"n": {"N": str(end)}}
        return page

    def get_item(self, **_: Any) -> dict[str, Any]:
        return {"Item": self.items[0]}


def store_of(*items: dict[str, Any]) -> Store:
    return Store(QueryClient(list(items)), "approvals", "audit_log", "spending")  # type: ignore[arg-type]


def row(approval_id: str, **extra: Any) -> dict[str, Any]:
    return {**_serialize(pending(approval_id=approval_id).model_dump()), **extra}


MALFORMED_ROWS = {
    "extra attribute": {"zz": {"S": "x"}},
    "string payload": {"payload": {"S": "x"}},
    "binary in payload": {"payload": {"M": {"body": {"B": b"\xff"}}}},
}


@pytest.mark.parametrize("extra", MALFORMED_ROWS.values(), ids=MALFORMED_ROWS.keys())
def test_malformed_row_is_skipped_and_logged(
    caplog: pytest.LogCaptureFixture, extra: dict[str, Any]
) -> None:
    store = store_of(row("BAD", **extra), row("GOOD"))
    with caplog.at_level(logging.ERROR):
        got = store.list_pending(limit=1)
    assert [a.approval_id for a in got] == ["GOOD"]
    assert "BAD" in caplog.text


def test_reading_a_malformed_row_by_id_is_still_an_error() -> None:
    with pytest.raises(StoreError):
        store_of(row("BAD", payload={"M": {"body": {"B": b"\xff"}}})).get_approval("BAD")


# F5: invalid bodies are 422, and never echoed ---------------------------------


@pytest.fixture
def api_client() -> Iterator[tuple[TestClient, ApiStore]]:
    calls: list[tuple[Any, ...]] = []
    store = ApiStore(calls)
    ex = Executor(store, FakeReader(calls, {}), FakeWriter(calls), clock=lambda: NOW)
    api.app.dependency_overrides[api.get_store] = lambda: store
    api.app.dependency_overrides[api.get_executor] = lambda: ex
    try:
        yield TestClient(api.app, raise_server_exceptions=False), store
    finally:
        api.app.dependency_overrides.clear()


@pytest.mark.parametrize("action", ["approve", "reject"])
@pytest.mark.parametrize(
    "body",
    [
        '{"expected_version": NaN}',
        '{"expected_version": Infinity}',
        '{"expected_version": 1e400}',
        '{"expected_version": 1, "reason": "\\ud800"}',
        '{"expected_version": 1, "\\ud800": 1}',
        '{"expected_version": ' + "9" * 50 + "}",
    ],
)
def test_odd_json_body_is_422(
    api_client: tuple[TestClient, ApiStore], action: str, body: str
) -> None:
    client, store = api_client
    store.add(pending())
    response = client.post(
        f"/approvals/{AID}/{action}",
        content=body,
        headers={"X-Approver": "eric", "content-type": "application/json"},
    )
    assert response.status_code == 422
    assert store.items[AID].status == "pending"


def test_422_names_the_field_but_never_echoes_the_value(
    api_client: tuple[TestClient, ApiStore],
) -> None:
    client, store = api_client
    store.add(pending())
    response = client.post(
        f"/approvals/{AID}/approve",
        json={"expected_version": "SECRET"},
        headers={"X-Approver": "eric"},
    )
    assert response.json()["detail"][0]["loc"] == ["body", "expected_version"]
    assert "SECRET" not in response.text


# F6: two updates of one deal cannot both pass the stale check -----------------


def test_parallel_updates_of_one_deal_write_once(rig: Rig) -> None:
    both_read = threading.Barrier(2)

    class SlowReader(FakeReader):
        def get_object(
            self,
            object_type: ObjectType,
            object_id: str,
            *,
            properties: Sequence[str] | None = None,
            associations: Sequence[ObjectType] | None = None,
        ) -> dict[str, Any]:
            got = super().get_object(object_type, object_id, properties=properties)
            with contextlib.suppress(threading.BrokenBarrierError):
                both_read.wait(timeout=0.5)  # met only if both reads precede both writes
            return got

    class SavingWriter(FakeWriter):
        def update_deal(self, deal_id: str, properties: Mapping[str, str]) -> dict[str, str | None]:
            reader.deals[deal_id].update(properties)
            return super().update_deal(deal_id, properties)

    reader = SlowReader(rig.calls, {"1001": {"amount": "8400"}})
    ex = Executor(rig.store, reader, SavingWriter(rig.calls), clock=lambda: NOW)
    items = [
        rig.store.add(
            deal(proposed={"amount": amount}).model_copy(update={"approval_id": f"A{amount}"})
        )
        for amount in ("9", "10")
    ]
    threads = [threading.Thread(target=ex.run, args=(item, "eric")) for item in items]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(a.status for a in rig.store.items.values()) == ["executed", "failed"]
    assert len(rig.writes()) == 1


# F7: object_ref must name the payload's target --------------------------------


@pytest.mark.parametrize("ref", ["deal#1002", "contact#1001", None])
@pytest.mark.parametrize("make", [note, deal])
def test_object_ref_not_matching_payload_is_refused(
    rig: Rig, make: Callable[[], Approval], ref: str | None
) -> None:
    done = rig.executor.run(rig.store.add(make().model_copy(update={"object_ref": ref})), "eric")
    assert done.status == "failed"
    assert done.reason == "invalid payload"
    assert done.result == {"errors": ["object_ref: mismatch"]}
    assert rig.reads() + rig.writes() == []


# F9 ---------------------------------------------------------------------------


def test_blank_bodies_are_refused_at_proposal_time() -> None:
    with pytest.raises(ValidationError):
        ProposeNoteInput(body=" \n\t", deal_id="1001")
    with pytest.raises(ValidationError):
        DraftEmailInput(contact_id="2001", subject="Hi", body="  ")


def test_category_with_trailing_newline_is_unknown() -> None:
    assert Policy._hubspot_detail(HubSpotError(400, "EVIL\n", "x"))["category"] == "UNKNOWN"

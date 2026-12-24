"""scripts/spending.py: what it prints, what it changes, and its exit codes."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import Any

import pytest

from agent.config import load_settings
from agent.errors import StoreError
from agent.store import Store, SwitchStatus
from scripts import spending
from tests.fake_spending import MemorySpendStore

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
SETTINGS = load_settings({})


class SwitchStore(MemorySpendStore):
    def __init__(self) -> None:
        super().__init__()
        self.switch = SwitchStatus(True, "2026-12-22T08:00:00.000Z")

    def switch_status(self) -> SwitchStatus:
        self._maybe_fail("switch_status")
        return self.switch

    def set_switch(self, enabled: bool, now: datetime) -> None:
        self._maybe_fail("set_switch")
        self.switch = SwitchStatus(enabled, now.isoformat())


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> SwitchStore:
    fake = SwitchStore()
    monkeypatch.setattr(Store, "from_settings", lambda _: fake)
    return fake


def run(command: str, **settings: Any) -> int:
    changed = dataclasses.replace(SETTINGS, **settings)
    return spending.main([command], settings=changed, clock=lambda: NOW)


def test_status_shows_the_switch_the_day_the_limits_and_open_runs(store, capsys):
    store.reserve("2026-12-23", "run#1", 24_800, 3_000_000)
    store.settle("2026-12-23", "run#1", 24_800, 24_800)
    store.reserve("2026-12-23", "run#2", 500_000, 3_000_000)
    assert run("status") == 0
    assert capsys.readouterr().out.splitlines() == [
        "switch: on (changed 2026-12-22T08:00:00.000Z)",
        "day: 2026-12-23 (UTC)",
        "committed: $0.5248 of $3.00",
        "left: $2.4752",
        "cap per run: $0.50",
        "open reservations: 1",
        "  run#2  $0.50",
        "An open reservation is a run in progress, or one that was killed.",
    ]


def test_control_characters_in_the_record_do_not_reach_the_terminal(store, capsys):
    store.switch = SwitchStatus(True, "now\x1b[2J")
    store.reserve("2026-12-23", "run\x1b[31m", 500_000, 3_000_000)
    assert run("status") == 0
    assert "\x1b" not in capsys.readouterr().out


def test_status_never_shows_less_than_nothing_left(store, capsys):
    store.committed["2026-12-23"] = 4_000_000
    assert run("status") == 0
    assert "left: $0.0000" in capsys.readouterr().out


def test_missing_switch_record_is_shown_as_off(store, capsys):
    store.switch = SwitchStatus(False, None)
    assert run("status") == 0
    assert "switch: off (no record" in capsys.readouterr().out


@pytest.mark.parametrize(("command", "enabled"), [("on", True), ("off", False)])
def test_on_and_off_set_the_switch_and_print_it(store, capsys, command, enabled):
    assert run(command) == 0
    assert store.switch.enabled is enabled
    assert f"switch: {command} (changed 2026-12-23" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["on", "off"])
def test_the_switch_works_with_invalid_amounts_and_an_unknown_model(store, command):
    assert run(command, run_cap_usd="x", daily_budget_usd="", anthropic_model="?") == 0


def test_status_with_an_invalid_amount_exits_2(store, capsys):
    assert run("status", daily_budget_usd="x") == 2
    assert "DAILY_BUDGET_USD" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("command", "method"),
    [("status", "day_status"), ("on", "set_switch"), ("off", "set_switch")],
)
def test_store_failure_exits_1_and_names_the_seed_script(store, capsys, command, method):
    store.spend_fail_on = method
    assert run(command) == 1
    assert "scripts/seed.py" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [[], ["maybe"]])
def test_unknown_command_exits_2(argv):
    with pytest.raises(SystemExit) as info:
        spending.main(argv, settings=SETTINGS)
    assert info.value.code == 2


def test_malformed_endpoint_exits_2():
    assert run("off", dynamodb_endpoint="not a url") == 2


def test_store_errors_never_look_like_success(monkeypatch):
    def broken(_: Any) -> Any:
        raise StoreError("down")

    monkeypatch.setattr(Store, "from_settings", broken)
    assert run("off") == 1

"""An in-memory SpendStore with the same rules as the DynamoDB one."""

from __future__ import annotations

from agent.errors import StoreError
from agent.spending import DayStatus


class MemorySpendStore:
    def __init__(self) -> None:
        self.enabled = True
        self.committed: dict[str, int] = {}
        self.open: dict[str, dict[str, int]] = {}
        self.settled: list[tuple[str, str, int, int]] = []
        self.spend_fail_on: str | None = None  # name of the method that raises StoreError

    def _maybe_fail(self, method: str) -> None:
        if self.spend_fail_on == method:
            raise StoreError(f"DynamoDB {method} failed: Down")

    def spending_enabled(self) -> bool:
        self._maybe_fail("spending_enabled")
        return self.enabled

    def reserve(self, day: str, run_id: str, amount: int, daily_limit: int) -> bool:
        self._maybe_fail("reserve")
        if self.committed.get(day, 0) > daily_limit - amount:
            return False
        self.committed[day] = self.committed.get(day, 0) + amount
        self.open.setdefault(day, {})[run_id] = amount
        return True

    def settle(self, day: str, run_id: str, reserved: int, actual: int) -> None:
        self._maybe_fail("settle")
        del self.open[day][run_id]
        self.committed[day] += actual - reserved
        self.settled.append((day, run_id, reserved, actual))

    def day_status(self, day: str) -> DayStatus:
        self._maybe_fail("day_status")
        return DayStatus(day, self.committed.get(day, 0), dict(self.open.get(day, {})))

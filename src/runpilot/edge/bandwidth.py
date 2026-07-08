"""Token-bucket bandwidth governor with priority lanes."""

from __future__ import annotations

import time
from enum import IntEnum


class Priority(IntEnum):
    P0_ALARM = 0
    P1_AGGREGATED = 1
    P2_RAW = 2


class BandwidthGovernor:
    def __init__(self, budget_bytes_hr: int) -> None:
        self._budget = budget_bytes_hr
        self._tokens = float(budget_bytes_hr)
        self._max_tokens = float(budget_bytes_hr)
        self._rate_per_sec = budget_bytes_hr / 3600.0
        self._last_refill = time.monotonic()
        self._used = 0

    def _refill(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_refill
        self._tokens = min(
            self._max_tokens, self._tokens + elapsed * self._rate_per_sec
        )
        self._last_refill = now

    def request(
        self, nbytes: int, priority: Priority = Priority.P1_AGGREGATED
    ) -> bool:
        if priority == Priority.P0_ALARM:
            self._used += nbytes
            return True
        self._refill()
        if self._tokens >= nbytes:
            self._tokens -= nbytes
            self._used += nbytes
            return True
        return False

    def stats(self) -> dict:
        self._refill()
        return {
            "budget_bytes_hr": self._budget,
            "tokens_remaining": self._tokens,
            "used_bytes": self._used,
            "utilization_pct": round(
                self._used / max(self._budget, 1) * 100, 2
            ),
        }

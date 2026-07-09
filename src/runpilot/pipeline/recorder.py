"""Recorder — persists enriched readings to DuckDB in periodic batches."""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Any

import structlog

from runpilot.db.timeseries import TimeSeriesDB
from runpilot.drivers.base import TagReading

_log = structlog.get_logger()

# ponytail: drop-oldest cap so a DuckDB stall can't grow memory unbounded
_MAX_BUFFER = 10_000


class Recorder:
    """Buffers TagReadings from the bus and batch-inserts into TimeSeriesDB."""

    def __init__(self, ts_db: TimeSeriesDB, flush_interval_s: float = 1.0) -> None:
        self._ts_db = ts_db
        self._flush_s = flush_interval_s
        self._buffer: deque[dict[str, Any]] = deque(maxlen=_MAX_BUFFER)
        self._task: asyncio.Task[None] | None = None
        self.readings_total = 0

    async def on_reading(self, r: TagReading) -> None:
        self.readings_total += 1
        self._buffer.append({
            "timestamp": r.timestamp_utc,
            "tag_id": r.tag_id,
            "device_id": r.device_id,
            "value": r.value,
            "raw_value": r.raw_value,
            "quality": r.quality.value,
            "unit": r.unit,
        })

    async def start(self) -> None:
        self._task = asyncio.create_task(self._flush_loop(), name="recorder-flush")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._flush()

    def _flush(self) -> None:
        if not self._buffer:
            return
        batch = list(self._buffer)
        self._buffer.clear()
        try:
            self._ts_db.insert_readings(batch)
        except Exception:
            _log.exception("recorder.flush_error", dropped=len(batch))

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(self._flush_s)
            self._flush()

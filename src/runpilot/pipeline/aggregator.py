"""Aggregator stage — tumbling windows with per-window statistics."""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import datetime, timezone

import structlog

from runpilot.drivers.base import Quality, TagReading
from runpilot.pipeline.stages import PipelineStage
from runpilot.proto_gen.runpilot.telemetry.v1.telemetry_pb2 import AggregatedPoint

_log = structlog.get_logger()
_MAX_BUCKET_VALUES = 100_000


def _parse_window(spec: str) -> int:
    """Parse '10s' / '1m' / '1h' / bare-int → seconds."""
    if spec.endswith("s"):
        return int(spec[:-1])
    if spec.endswith("m"):
        return int(spec[:-1]) * 60
    if spec.endswith("h"):
        return int(spec[:-1]) * 3600
    return int(spec)


class AggregatorStage(PipelineStage):
    """
    Epoch-aligned tumbling windows.
    flush_windows() emits completed buckets; call it periodically.
    """

    def __init__(
        self,
        stage_id: str = "aggregator",
        windows: list[str] | None = None,
        deadband: dict[str, float] | None = None,
    ) -> None:
        super().__init__(stage_id)
        self._window_secs = [_parse_window(w) for w in (windows or ["1m", "5m", "1h"])]
        self._deadband = deadband or {}
        # (tag_id, device_id, window_s, window_id) → [float, ...]
        self._buckets: dict[tuple[str, str, int, int], list[float]] = defaultdict(list)
        # (tag_id, device_id, window_s) → last published mean
        self._last_mean: dict[tuple[str, str, int], float] = {}

    async def process(self, reading: TagReading) -> TagReading | None:
        if reading.quality == Quality.BAD:
            return reading
        try:
            fv = float(reading.value)
        except (TypeError, ValueError):
            return reading

        ts_s = reading.timestamp_utc.timestamp()
        for ws in self._window_secs:
            wid = int(ts_s // ws)
            bucket = self._buckets[(reading.tag_id, reading.device_id, ws, wid)]
            if len(bucket) >= _MAX_BUCKET_VALUES:
                continue
            bucket.append(fv)
        return reading

    def flush_windows(self, now_s: float | None = None) -> list[AggregatedPoint]:
        """Flush completed windows and return AggregatedPoints."""
        if now_s is None:
            now_s = datetime.now(timezone.utc).timestamp()

        results: list[AggregatedPoint] = []
        done: list[tuple[str, str, int, int]] = []

        for (tag_id, device_id, ws, wid), vals in self._buckets.items():
            if int(now_s // ws) <= wid:  # window still open
                continue
            done.append((tag_id, device_id, ws, wid))

            mean_val = statistics.mean(vals)
            db_key = (tag_id, device_id, ws)
            last = self._last_mean.get(db_key)
            db = self._deadband.get(tag_id, 0.0)
            if last is not None and abs(mean_val - last) < db:
                continue  # deadband suppression

            self._last_mean[db_key] = mean_val

            pt = AggregatedPoint()
            pt.window_start_ms = wid * ws * 1000
            pt.window_end_ms = (wid + 1) * ws * 1000
            pt.tag_id = tag_id
            pt.device_id = device_id
            pt.min = min(vals)
            pt.max = max(vals)
            pt.mean = mean_val
            pt.std = statistics.stdev(vals) if len(vals) > 1 else 0.0
            pt.count = len(vals)
            pt.first = vals[0]
            pt.last = vals[-1]
            results.append(pt)

        for k in done:
            del self._buckets[k]

        return results

    async def process_batch(self, readings: list[TagReading]) -> list[TagReading]:
        for r in readings:
            await self.process(r)
        return readings

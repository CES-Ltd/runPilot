"""Validator stage — type coercion, range checks, staleness detection."""

from __future__ import annotations

import math
from datetime import datetime, timezone

from runpilot.drivers.base import Quality, TagReading
from runpilot.pipeline.stages import PipelineStage


class ValidatorStage(PipelineStage):
    """
    Coerces values to float, flags out-of-range and stale readings.
    Never drops — flags and forwards.
    """

    def __init__(
        self,
        stage_id: str = "validator",
        *,
        soft_limits: dict[str, tuple[float, float]] | None = None,
        hard_limits: dict[str, tuple[float, float]] | None = None,
        stale_threshold_s: float = 60.0,
    ) -> None:
        super().__init__(stage_id)
        self._soft = soft_limits or {}
        self._hard = hard_limits or {}
        self._stale_s = stale_threshold_s

    async def process(self, reading: TagReading) -> TagReading:
        quality = reading.quality
        value = reading.value

        # coerce to float; mark BAD if impossible
        if not isinstance(value, float):
            if isinstance(value, bool):
                value = float(value)
            elif isinstance(value, int):
                value = float(value)
            else:
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    quality = Quality.BAD

        # staleness
        age_s = (datetime.now(timezone.utc) - reading.timestamp_utc).total_seconds()
        if age_s > self._stale_s and quality != Quality.BAD:
            quality = Quality.UNCERTAIN

        # range checks (only on valid floats)
        if isinstance(value, float) and not math.isnan(value):
            lo_h, hi_h = self._hard.get(reading.tag_id, (-math.inf, math.inf))
            if value < lo_h or value > hi_h:
                quality = Quality.BAD
            elif quality != Quality.BAD:
                lo_s, hi_s = self._soft.get(reading.tag_id, (-math.inf, math.inf))
                if (value < lo_s or value > hi_s) and quality == Quality.GOOD:
                    quality = Quality.UNCERTAIN

        return TagReading(
            timestamp_utc=reading.timestamp_utc,
            tag_id=reading.tag_id,
            value=value,
            raw_value=reading.raw_value,
            quality=quality,
            unit=reading.unit,
            data_type=reading.data_type,
            device_id=reading.device_id,
            sequence=reading.sequence,
        )

    async def process_batch(self, readings: list[TagReading]) -> list[TagReading]:
        return [await self.process(r) for r in readings]

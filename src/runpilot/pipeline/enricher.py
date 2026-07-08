"""Enricher stage — unit conversion and computed tags."""

from __future__ import annotations

from datetime import datetime, timezone

from runpilot.drivers.base import Quality, TagReading
from runpilot.pipeline.stages import PipelineStage


class EnricherStage(PipelineStage):
    """
    Applies unit conversions and evaluates computed tags.

    unit_conversions: {tag_id -> (scale_factor, offset, target_unit)}
    computed_tags:    {new_tag_id -> expression_str}  variables = current tag values
    """

    def __init__(
        self,
        stage_id: str = "enricher",
        *,
        unit_conversions: dict[str, tuple[float, float, str]] | None = None,
        computed_tags: dict[str, str] | None = None,
    ) -> None:
        super().__init__(stage_id)
        self._conversions = unit_conversions or {}
        self._computed = computed_tags or {}
        self._latest: dict[str, float] = {}

    async def process(self, reading: TagReading) -> TagReading:
        value = reading.value
        unit = reading.unit

        # track latest float value for computed tags
        try:
            self._latest[reading.tag_id] = float(value)
        except (TypeError, ValueError):
            pass

        # unit conversion
        if reading.tag_id in self._conversions:
            scale, offset, new_unit = self._conversions[reading.tag_id]
            try:
                value = float(value) * scale + offset
                unit = new_unit
            except (TypeError, ValueError):
                pass

        return TagReading(
            timestamp_utc=reading.timestamp_utc,
            tag_id=reading.tag_id,
            value=value,
            raw_value=reading.raw_value,
            quality=reading.quality,
            unit=unit,
            data_type=reading.data_type,
            device_id=reading.device_id,
            sequence=reading.sequence,
        )

    def compute_tags(self, device_id: str, sequence: int) -> list[TagReading]:
        """Evaluate computed tag expressions and return synthetic readings."""
        now = datetime.now(timezone.utc)
        results: list[TagReading] = []
        ns = dict(self._latest)
        for tag_id, expr in self._computed.items():
            try:
                # ponytail: restricted eval — no builtins, only tag values in scope
                val = eval(expr, {"__builtins__": {}}, ns)  # noqa: PGH001
                results.append(
                    TagReading(
                        timestamp_utc=now,
                        tag_id=tag_id,
                        value=float(val),
                        raw_value=float(val),
                        quality=Quality.GOOD,
                        unit="",
                        data_type="float64",
                        device_id=device_id,
                        sequence=sequence,
                    )
                )
            except Exception:
                pass
        return results

    async def process_batch(self, readings: list[TagReading]) -> list[TagReading]:
        return [await self.process(r) for r in readings]

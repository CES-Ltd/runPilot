"""Pipeline processing stage interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from runpilot.drivers.base import TagReading


class PipelineStage(ABC):
    """Base class for validate/enrich/aggregate stages."""

    def __init__(self, stage_id: str) -> None:
        self.stage_id = stage_id

    @abstractmethod
    async def process(self, reading: TagReading) -> TagReading | None:
        """Process a reading. Return None to drop."""
        ...

    @abstractmethod
    async def process_batch(self, readings: list[TagReading]) -> list[TagReading]:
        """Process a batch of readings."""
        ...

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def health(self) -> dict[str, Any]:
        return {"stage_id": self.stage_id, "healthy": True}

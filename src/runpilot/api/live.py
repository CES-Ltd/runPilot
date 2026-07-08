"""Live telemetry fan-out — bridges the NATS bus to SSE clients."""

from __future__ import annotations

import asyncio

from runpilot.drivers.base import TagReading


class LiveFeed:
    """Fans enriched readings out to per-client bounded queues."""

    def __init__(self, maxsize: int = 500) -> None:
        self._maxsize = maxsize
        self._queues: set[asyncio.Queue[TagReading]] = set()

    def register(self) -> asyncio.Queue[TagReading]:
        q: asyncio.Queue[TagReading] = asyncio.Queue(maxsize=self._maxsize)
        self._queues.add(q)
        return q

    def unregister(self, q: asyncio.Queue[TagReading]) -> None:
        self._queues.discard(q)

    async def on_reading(self, reading: TagReading) -> None:
        for q in self._queues:
            try:
                q.put_nowait(reading)
            except asyncio.QueueFull:
                # ponytail: drop for slow clients — SSE is best-effort
                pass

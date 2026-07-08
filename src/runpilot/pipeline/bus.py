"""Thin async NATS wrapper — serialization + subject namespace for the pipeline."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import nats
import nats.aio.client

from runpilot.drivers.base import Quality, TagReading
from runpilot.proto_gen.runpilot.telemetry.v1.telemetry_pb2 import (
    AggregatedPoint,
    TelemetryPoint,
)
from runpilot.proto_gen.runpilot.telemetry.v1.telemetry_pb2 import (
    Quality as ProtoQuality,
)

_Q_MAP: dict[Quality, int] = {
    Quality.GOOD: ProtoQuality.QUALITY_GOOD,
    Quality.UNCERTAIN: ProtoQuality.QUALITY_UNCERTAIN,
    Quality.BAD: ProtoQuality.QUALITY_BAD,
}
_Q_REV: dict[int, Quality] = {v: k for k, v in _Q_MAP.items()}


def reading_to_proto(r: TagReading) -> TelemetryPoint:
    pt = TelemetryPoint()
    pt.timestamp_unix_ms = int(r.timestamp_utc.timestamp() * 1000)
    pt.tag_id = r.tag_id
    pt.device_id = r.device_id
    try:
        pt.value = float(r.value)
    except (TypeError, ValueError):
        pass
    try:
        pt.raw_value = float(r.raw_value)
    except (TypeError, ValueError):
        pass
    pt.quality = _Q_MAP.get(r.quality, ProtoQuality.QUALITY_UNSPECIFIED)
    pt.unit.symbol = r.unit
    pt.data_type = r.data_type
    pt.sequence = r.sequence
    return pt


def proto_to_reading(pt: TelemetryPoint) -> TagReading:
    ts = datetime.fromtimestamp(pt.timestamp_unix_ms / 1000, tz=timezone.utc)
    return TagReading(
        timestamp_utc=ts,
        tag_id=pt.tag_id,
        value=pt.value,
        raw_value=pt.raw_value,
        quality=_Q_REV.get(pt.quality, Quality.BAD),
        unit=pt.unit.symbol,
        data_type=pt.data_type,
        device_id=pt.device_id,
        sequence=pt.sequence,
    )


def _safe_tag(tag_id: str) -> str:
    # ponytail: replace dots/slashes so NATS wildcards (. and >) stay unambiguous
    return tag_id.replace(".", "_").replace("/", "_")


class NATSBus:
    """Async NATS client wrapper. Auto-reconnect via nats-py's built-in retry."""

    def __init__(self, url: str = "nats://localhost:4222") -> None:
        self._url = url
        self._nc: nats.aio.client.Client | None = None

    async def connect(self) -> None:
        self._nc = await nats.connect(
            self._url,
            reconnect_time_wait=2,
            max_reconnect_attempts=-1,
        )

    async def disconnect(self) -> None:
        if self._nc and not self._nc.is_closed:
            try:
                await asyncio.wait_for(self._nc.drain(), timeout=5.0)
            except (asyncio.TimeoutError, Exception):
                await self._nc.close()

    @property
    def nc(self) -> nats.aio.client.Client:
        if self._nc is None:
            raise RuntimeError("NATSBus not connected")
        return self._nc

    def subject(self, stage: str, device_id: str, tag_id: str) -> str:
        return f"{stage}.{device_id}.{_safe_tag(tag_id)}"

    async def publish_reading(self, stage: str, r: TagReading) -> None:
        subj = self.subject(stage, r.device_id, r.tag_id)
        await self.nc.publish(subj, reading_to_proto(r).SerializeToString())

    async def publish_aggregated(self, stage: str, pt: AggregatedPoint) -> None:
        subj = f"{stage}.{pt.device_id}.{_safe_tag(pt.tag_id)}"
        await self.nc.publish(subj, pt.SerializeToString())

    async def subscribe(
        self,
        subject: str,
        callback: Callable[[TagReading], Awaitable[None]],
    ) -> Any:
        async def _cb(msg: Any) -> None:
            pt = TelemetryPoint()
            pt.ParseFromString(msg.data)
            await callback(proto_to_reading(pt))

        return await self.nc.subscribe(subject, cb=_cb)

    async def health(self) -> dict[str, Any]:
        if self._nc is None or self._nc.is_closed:
            return {"healthy": False, "reason": "disconnected"}
        return {"healthy": True, "stats": self._nc.stats}

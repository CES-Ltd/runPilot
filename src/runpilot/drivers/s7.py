"""Siemens S7 driver — pyS7 (pure Python, async, ISO-on-TCP).

Tag addresses use pyS7-native syntax, passed through opaquely:
    DB1,X0.0   bit 0 of DB1        DB1,I30   INT at byte 30
    DB1,R40    REAL at byte 40     M54.4     marker bit
    IW22       input word          QR24      output REAL

extra: rack (default 0), slot (default 0). Port default 102.
S7-1200/1500 need "Optimized block access" OFF on the DB and GET/PUT
communication enabled in TIA Portal protection settings.
"""

from __future__ import annotations

import itertools
from typing import Any

from pyS7 import AsyncS7Client

from runpilot.config.schema import DeviceConfig, TagConfig
from runpilot.drivers.base import (
    ConnectionState,
    DriverCapabilities,
    Quality,
    TagReading,
)

_seq = itertools.count(1)


class S7Driver:
    def __init__(self, config: DeviceConfig) -> None:
        self._config = config
        self._state = ConnectionState.INIT
        self._tags: dict[str, TagConfig] = {
            t.name: t for g in config.poll_groups for t in g.tags
        }
        self._client: AsyncS7Client | None = None

    @property
    def device_id(self) -> str:
        return self._config.id

    @property
    def state(self) -> ConnectionState:
        return self._state

    async def connect(self) -> None:
        self._state = ConnectionState.CONNECTING
        extra = self._config.extra
        self._client = AsyncS7Client(
            address=self._config.host,
            rack=int(extra.get("rack", 0)),
            slot=int(extra.get("slot", 0)),
            port=self._config.port or 102,
            timeout=float(extra.get("timeout_s", 5.0)),
        )
        try:
            await self._client.connect()
        except Exception:
            self._state = ConnectionState.DISCONNECTED
            self._client = None
            raise
        self._state = ConnectionState.CONNECTED

    async def disconnect(self) -> None:
        if self._client:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None
        self._state = ConnectionState.DISCONNECTED

    async def read_tags(self, tag_ids: list[str]) -> list[TagReading]:
        if self._state != ConnectionState.CONNECTED or not self._client:
            return [self._bad(tid) for tid in tag_ids]

        known = [(tid, self._tags[tid]) for tid in tag_ids if tid in self._tags]
        readings: dict[str, TagReading] = {
            tid: self._bad(tid) for tid in tag_ids
        }
        if known:
            try:
                # pyS7 groups contiguous tags into multi-var reads itself
                results = await self._client.read_detailed(
                    [tag.address for _, tag in known]
                )
                for (tid, tag), res in zip(known, results):
                    if res.success:
                        readings[tid] = self._reading(tid, tag, res.value)
            except Exception:
                self._state = ConnectionState.DISCONNECTED
        return [readings[tid] for tid in tag_ids]

    def _reading(self, tag_id: str, tag: TagConfig, raw: Any) -> TagReading:
        value = (
            raw * tag.scale_factor + tag.scale_offset
            if isinstance(raw, (int, float)) and not isinstance(raw, bool)
            else raw
        )
        return TagReading.now(
            tag_id=tag_id,
            value=value,
            raw_value=raw,
            quality=Quality.GOOD,
            unit=tag.unit,
            data_type=tag.data_type,
            device_id=self.device_id,
            sequence=next(_seq),
        )

    def _bad(self, tag_id: str) -> TagReading:
        tag = self._tags.get(tag_id)
        return TagReading.now(
            tag_id=tag_id,
            value=None,
            raw_value=None,
            quality=Quality.BAD,
            unit=tag.unit if tag else "",
            data_type=tag.data_type if tag else "unknown",
            device_id=self.device_id,
            sequence=next(_seq),
        )

    async def write_tag(self, tag_id: str, value: Any) -> None:
        if not self._config.extra.get("write_enabled"):
            raise PermissionError("Write not enabled for this device")
        tag = self._tags.get(tag_id)
        if not tag or not tag.writable:
            raise ValueError(f"Tag {tag_id!r} not writable")
        if not self._client:
            raise ConnectionError("Not connected")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if tag.scale_factor == 0:
                raise ValueError(f"Tag {tag_id!r} has scale_factor=0")
            value = (value - tag.scale_offset) / tag.scale_factor
            if tag.data_type not in ("float32", "float64"):
                value = int(value)
        await self._client.write([tag.address], [value])

    async def subscribe(self, tag_ids: list[str], callback: Any) -> None:
        raise NotImplementedError("S7 is poll-only; use DriverManager polling")

    async def health_check(self) -> bool:
        return self._state == ConnectionState.CONNECTED and self._client is not None

    def get_capabilities(self) -> DriverCapabilities:
        return DriverCapabilities(
            supports_subscription=False,
            supports_write=True,
            supports_browse=False,
            max_concurrent_reads=1,
            protocols=["s7"],
        )

"""EtherNet/IP driver — pycomm3 LogixDriver (Allen-Bradley Logix/Micro800).

Tag addresses are pycomm3-native symbolic names, passed through opaquely:
    MyTag    Program:Main.Counter    MyUDT.Member.Sub    MyArray[3]
Scalar tags only — address array elements individually.

extra: slot (default 0). pycomm3 is sync; calls run in a thread behind a
per-device lock (the client is not thread-safe).
"""

from __future__ import annotations

import asyncio
import itertools
from typing import Any

from pycomm3 import LogixDriver

from runpilot.config.schema import DeviceConfig, TagConfig
from runpilot.drivers.base import (
    ConnectionState,
    DriverCapabilities,
    Quality,
    TagReading,
)

_seq = itertools.count(1)


class EtherNetIPDriver:
    def __init__(self, config: DeviceConfig) -> None:
        self._config = config
        self._state = ConnectionState.INIT
        self._tags: dict[str, TagConfig] = {
            t.name: t for g in config.poll_groups for t in g.tags
        }
        self._plc: LogixDriver | None = None
        self._lock = asyncio.Lock()

    async def _call(self, fn: Any, /, *args: Any) -> Any:
        # ponytail: per-device lock + to_thread; a pool if throughput matters
        async with self._lock:
            return await asyncio.to_thread(fn, *args)

    @property
    def device_id(self) -> str:
        return self._config.id

    @property
    def state(self) -> ConnectionState:
        return self._state

    def _path(self) -> str:
        slot = self._config.extra.get("slot", 0)
        return f"{self._config.host}/{slot}"

    async def connect(self) -> None:
        self._state = ConnectionState.CONNECTING
        plc = LogixDriver(self._path())
        try:
            await asyncio.to_thread(plc.open)
        except Exception:
            self._state = ConnectionState.DISCONNECTED
            raise
        self._plc = plc
        self._state = ConnectionState.CONNECTED

    async def disconnect(self) -> None:
        if self._plc:
            try:
                await asyncio.to_thread(self._plc.close)
            except Exception:
                pass
            self._plc = None
        self._state = ConnectionState.DISCONNECTED

    async def read_tags(self, tag_ids: list[str]) -> list[TagReading]:
        if self._state != ConnectionState.CONNECTED or not self._plc:
            return [self._bad(tid) for tid in tag_ids]

        known = [(tid, self._tags[tid]) for tid in tag_ids if tid in self._tags]
        readings: dict[str, TagReading] = {tid: self._bad(tid) for tid in tag_ids}
        if known:
            try:
                # pycomm3 packs multiple tags into one Multiple Service Packet
                results = await self._call(
                    self._plc.read, *[tag.address for _, tag in known]
                )
                if not isinstance(results, list):
                    results = [results]
                for (tid, tag), res in zip(known, results):
                    if res.error is None:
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
        if not self._plc:
            raise ConnectionError("Not connected")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if tag.scale_factor == 0:
                raise ValueError(f"Tag {tag_id!r} has scale_factor=0")
            value = (value - tag.scale_offset) / tag.scale_factor
            if tag.data_type not in ("float32", "float64"):
                value = int(value)
        result = await self._call(self._plc.write, (tag.address, value))
        if getattr(result, "error", None):
            raise IOError(f"Write failed: {result.error}")

    async def subscribe(self, tag_ids: list[str], callback: Any) -> None:
        raise NotImplementedError("EtherNet/IP is poll-only; use DriverManager")

    async def health_check(self) -> bool:
        if not self._plc or self._state != ConnectionState.CONNECTED:
            return False
        return bool(getattr(self._plc, "connected", True))

    async def browse(self) -> list[dict[str, str]]:
        """Controller tag list via pycomm3 get_tag_list()."""
        if not self._plc:
            raise ConnectionError("not connected")
        tags = await self._call(self._plc.get_tag_list)
        out = []
        for t in tags or []:
            name = t.get("tag_name") if isinstance(t, dict) else str(t)
            if not name:
                continue
            dt = t.get("data_type_name", "") if isinstance(t, dict) else ""
            out.append({"address": name, "name": name.lower(),
                        "data_type": str(dt)})
        return out

    def get_capabilities(self) -> DriverCapabilities:
        return DriverCapabilities(
            supports_subscription=False,
            supports_write=True,
            supports_browse=True,
            max_concurrent_reads=1,
            protocols=["ethernet_ip"],
        )

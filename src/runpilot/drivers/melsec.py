"""Mitsubishi MELSEC MC-protocol driver — pymcprotocol Type3E.

Tag addresses use native device notation: D100, W1A0, R20 (word devices);
M100, X10, Y20 (bit devices, data_type must be bool). 32-bit types read a
dword and are decoded per DeviceConfig.byte_order (Mitsubishi is typically
little-word-order — use byte_order: big_word_swap).

extra: plctype ("Q"|"L"|"QnA"|"iQ-R"|"iQ-L", default "Q").
Port must be set explicitly (assigned in GX Works). pymcprotocol is sync;
calls run in a thread behind a per-device lock.
FX3 and older (programming-port protocol) are not supported.
"""

from __future__ import annotations

import asyncio
import itertools
import re
import struct
from typing import Any

import pymcprotocol

from runpilot.config.schema import ByteOrder, DeviceConfig, TagConfig
from runpilot.drivers.base import (
    ConnectionState,
    DriverCapabilities,
    Quality,
    TagReading,
)
from runpilot.drivers.modbus import _decode_registers

_seq = itertools.count(1)

_BIT_PREFIXES = ("X", "Y", "M", "L", "F", "V", "B", "S")
_ADDR_RE = re.compile(r"^[A-Z]{1,3}[0-9A-F]+$")
_DWORD_TYPES = ("int32", "uint32", "float32")


def _is_bit_device(address: str) -> bool:
    # word prefixes that start with a bit letter (SD, SW, SM) are word devices
    return address.startswith(_BIT_PREFIXES) and not address.startswith(
        ("SD", "SW", "SM")
    )


def _dword_to_regs(dword: int) -> list[int]:
    """pymcprotocol returns dwords as signed ints (low word first)."""
    packed = struct.pack("<i", dword) if dword < 0 else struct.pack("<I", dword)
    lo, hi = struct.unpack("<HH", packed)
    return [lo, hi]  # register order as read off the wire (low word first)


class MelsecDriver:
    def __init__(self, config: DeviceConfig) -> None:
        self._config = config
        self._state = ConnectionState.INIT
        self._tags: dict[str, TagConfig] = {
            t.name: t for g in config.poll_groups for t in g.tags
        }
        for tid, tag in self._tags.items():
            if not _ADDR_RE.match(tag.address):
                raise ValueError(f"Invalid MELSEC address for {tid!r}: {tag.address}")
        self._plc: pymcprotocol.Type3E | None = None
        self._lock = asyncio.Lock()

    async def _call(self, fn: Any, /, *args: Any, **kw: Any) -> Any:
        async with self._lock:
            return await asyncio.to_thread(fn, *args, **kw)

    @property
    def device_id(self) -> str:
        return self._config.id

    @property
    def state(self) -> ConnectionState:
        return self._state

    async def connect(self) -> None:
        self._state = ConnectionState.CONNECTING
        plc = pymcprotocol.Type3E(plctype=self._config.extra.get("plctype", "Q"))
        try:
            await asyncio.to_thread(plc.connect, self._config.host, self._config.port)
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

        readings: dict[str, TagReading] = {tid: self._bad(tid) for tid in tag_ids}
        words: list[tuple[str, TagConfig]] = []
        dwords: list[tuple[str, TagConfig]] = []
        bits: list[tuple[str, TagConfig]] = []
        for tid in tag_ids:
            tag = self._tags.get(tid)
            if tag is None:
                continue
            if _is_bit_device(tag.address):
                bits.append((tid, tag))
            elif tag.data_type in _DWORD_TYPES:
                dwords.append((tid, tag))
            else:
                words.append((tid, tag))

        try:
            if words or dwords:
                # randomread handles scattered addresses in one round trip
                word_vals, dword_vals = await self._call(
                    self._plc.randomread,
                    [tag.address for _, tag in words],
                    [tag.address for _, tag in dwords],
                )
                for (tid, tag), raw in zip(words, word_vals):
                    if tag.data_type == "int16" and raw >= 32768:
                        raw -= 65536
                    elif tag.data_type == "uint16" and raw < 0:
                        raw += 65536
                    readings[tid] = self._reading(tid, tag, raw)
                for (tid, tag), dw in zip(dwords, dword_vals):
                    raw = _decode_registers(
                        _dword_to_regs(dw), tag.data_type,
                        # regs are low-word-first; big_word_swap = native order
                        self._config.byte_order
                        if self._config.byte_order != ByteOrder.big
                        else ByteOrder.big_word_swap,
                    )
                    readings[tid] = self._reading(tid, tag, raw)
            for tid, tag in bits:
                (bit,) = await self._call(
                    self._plc.batchread_bitunits, tag.address, 1
                )
                readings[tid] = self._reading(tid, tag, bool(bit))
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
        if _is_bit_device(tag.address):
            await self._call(
                self._plc.batchwrite_bitunits, tag.address, [int(bool(value))]
            )
            return
        if tag.scale_factor == 0:
            raise ValueError(f"Tag {tag_id!r} has scale_factor=0")
        raw_f = (value - tag.scale_offset) / tag.scale_factor
        if tag.data_type == "float32":
            raw = struct.unpack("<i", struct.pack("<f", raw_f))[0]
        else:
            raw = int(raw_f)
        if tag.data_type in _DWORD_TYPES:
            await self._call(
                self._plc.randomwrite, [], [], [tag.address], [raw]
            )
        else:
            await self._call(
                self._plc.randomwrite, [tag.address], [raw], [], []
            )

    async def subscribe(self, tag_ids: list[str], callback: Any) -> None:
        raise NotImplementedError("MELSEC is poll-only; use DriverManager")

    async def health_check(self) -> bool:
        return self._state == ConnectionState.CONNECTED and self._plc is not None

    def get_capabilities(self) -> DriverCapabilities:
        return DriverCapabilities(
            supports_subscription=False,
            supports_write=True,
            supports_browse=False,
            max_concurrent_reads=1,
            protocols=["melsec"],
        )

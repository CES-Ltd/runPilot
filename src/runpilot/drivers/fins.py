"""Omron FINS/UDP driver — hand-rolled codec, stdlib only.

FINS is an open, published spec; the fixed-format frames beat a thin
unmaintained dependency. Word-area access only:
    DM100 / D100   data memory      CIO50   CIO area
    W10            work area        H20     holding      A100  auxiliary

32-bit types read two words and decode per DeviceConfig.byte_order (Omron
32-bit word order varies by convention — default big_word_swap = low word
first). data_type bool reads one word → value = word != 0.

extra: da1 (PLC node, default = last octet of host IP), sa1 (source node,
default 1), timeout_s (default 2.0). Port default 9600/UDP.
# ponytail: bit areas + contiguous-run merging deferred; the read command
# natively supports count so merging slots in later.
"""

from __future__ import annotations

import asyncio
import itertools
import re
import struct
from typing import Any

from runpilot.config.schema import ByteOrder, DeviceConfig, TagConfig
from runpilot.drivers.base import (
    ConnectionState,
    DriverCapabilities,
    Quality,
    TagReading,
)
from runpilot.drivers.modbus import _decode_registers

_seq = itertools.count(1)

# word-access memory area codes
_AREAS = {"DM": 0x82, "D": 0x82, "CIO": 0xB0, "W": 0xB1, "H": 0xB2, "A": 0xB3}
_ADDR_RE = re.compile(r"^(DM|CIO|D|W|H|A)(\d+)$")
_DWORD_TYPES = ("int32", "uint32", "float32")

_MEMORY_READ = b"\x01\x01"
_MEMORY_WRITE = b"\x01\x02"


def _parse_address(address: str) -> tuple[int, int]:
    m = _ADDR_RE.match(address)
    if not m:
        raise ValueError(f"Invalid FINS address: {address}")
    return _AREAS[m.group(1)], int(m.group(2))


def _header(dna: int, da1: int, sna: int, sa1: int, sid: int) -> bytes:
    # ICF=0x80 (command, response required), RSV, GCT=0x02
    return bytes([0x80, 0x00, 0x02, dna, da1, 0x00, sna, sa1, 0x00, sid])


class _FinsProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.futures: dict[int, asyncio.Future[bytes]] = {}

    def datagram_received(self, data: bytes, addr: Any) -> None:
        if len(data) < 12:
            return
        sid = data[9]
        fut = self.futures.pop(sid, None)
        if fut and not fut.done():
            fut.set_result(data)

    def error_received(self, exc: Exception) -> None:
        for fut in self.futures.values():
            if not fut.done():
                fut.set_exception(exc)
        self.futures.clear()


class FinsDriver:
    def __init__(self, config: DeviceConfig) -> None:
        self._config = config
        self._state = ConnectionState.INIT
        self._tags: dict[str, TagConfig] = {
            t.name: t for g in config.poll_groups for t in g.tags
        }
        for tid, tag in self._tags.items():
            _parse_address(tag.address)  # fail fast on bad config
        extra = config.extra
        self._dna = int(extra.get("dna", 0))
        self._da1 = int(extra.get("da1", self._default_da1(config.host)))
        self._sna = int(extra.get("sna", 0))
        self._sa1 = int(extra.get("sa1", 1))
        self._timeout = float(extra.get("timeout_s", 2.0))
        self._sid = itertools.cycle(range(1, 256))
        self._transport: asyncio.DatagramTransport | None = None
        self._protocol: _FinsProtocol | None = None

    @staticmethod
    def _default_da1(host: str) -> int:
        # Omron convention: FINS node = last octet of the IP
        try:
            return int(host.rsplit(".", 1)[-1])
        except ValueError:
            return 0

    @property
    def device_id(self) -> str:
        return self._config.id

    @property
    def state(self) -> ConnectionState:
        return self._state

    async def connect(self) -> None:
        self._state = ConnectionState.CONNECTING
        loop = asyncio.get_running_loop()
        self._transport, self._protocol = await loop.create_datagram_endpoint(
            _FinsProtocol,
            remote_addr=(self._config.host, self._config.port or 9600),
        )
        # UDP "connect" always succeeds — do a real round trip to verify
        if not await self.health_check():
            await self.disconnect()
            raise ConnectionError(
                f"FINS no response from {self._config.host}:{self._config.port}"
            )
        self._state = ConnectionState.CONNECTED

    async def disconnect(self) -> None:
        if self._transport:
            self._transport.close()
            self._transport = None
        self._protocol = None
        self._state = ConnectionState.DISCONNECTED

    async def _request(self, command: bytes, body: bytes) -> bytes:
        """Send one FINS command, await the SID-matched response payload."""
        if not self._transport or not self._protocol:
            raise ConnectionError("Not connected")
        sid = next(self._sid)
        fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        self._protocol.futures[sid] = fut
        frame = _header(self._dna, self._da1, self._sna, self._sa1, sid)
        self._transport.sendto(frame + command + body)
        try:
            data = await asyncio.wait_for(fut, timeout=self._timeout)
        finally:
            self._protocol.futures.pop(sid, None)
        end_code = struct.unpack(">H", data[12:14])[0]
        if end_code != 0:
            raise IOError(f"FINS end code 0x{end_code:04X}")
        return data[14:]

    async def _read_words(self, area: int, addr: int, count: int) -> list[int]:
        body = bytes([area]) + struct.pack(">HB", addr, 0) + struct.pack(">H", count)
        payload = await self._request(_MEMORY_READ, body)
        return list(struct.unpack(f">{count}H", payload[: count * 2]))

    async def read_tags(self, tag_ids: list[str]) -> list[TagReading]:
        if self._state != ConnectionState.CONNECTED:
            return [self._bad(tid) for tid in tag_ids]
        out: list[TagReading] = []
        for tid in tag_ids:
            tag = self._tags.get(tid)
            if tag is None:
                out.append(self._bad(tid))
                continue
            try:
                area, addr = _parse_address(tag.address)
                count = 2 if tag.data_type in _DWORD_TYPES else 1
                regs = await self._read_words(area, addr, count)
                if tag.data_type == "bool":
                    raw: Any = regs[0] != 0
                else:
                    raw = _decode_registers(
                        regs, tag.data_type,
                        self._config.byte_order
                        if self._config.byte_order != ByteOrder.big
                        else ByteOrder.big_word_swap,
                    )
                out.append(self._reading(tid, tag, raw))
            except Exception:
                out.append(self._bad(tid))
        return out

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
        area, addr = _parse_address(tag.address)
        if tag.scale_factor == 0:
            raise ValueError(f"Tag {tag_id!r} has scale_factor=0")
        raw_f = (value - tag.scale_offset) / tag.scale_factor
        if tag.data_type in _DWORD_TYPES:
            if tag.data_type == "float32":
                packed = struct.pack(">f", raw_f)
            else:
                packed = struct.pack(">i", int(raw_f))
            hi, lo = struct.unpack(">HH", packed)
            words, count = [lo, hi], 2  # low word first (big_word_swap default)
        else:
            words, count = [int(raw_f) & 0xFFFF], 1
        body = (
            bytes([area])
            + struct.pack(">HB", addr, 0)
            + struct.pack(">H", count)
            + struct.pack(f">{count}H", *words)
        )
        await self._request(_MEMORY_WRITE, body)

    async def subscribe(self, tag_ids: list[str], callback: Any) -> None:
        raise NotImplementedError("FINS is poll-only; use DriverManager polling")

    async def health_check(self) -> bool:
        """Round-trip a 1-word read of the first configured tag."""
        try:
            if self._tags:
                tag = next(iter(self._tags.values()))
                area, addr = _parse_address(tag.address)
            else:
                area, addr = _AREAS["DM"], 0
            await self._read_words(area, addr, 1)
            return True
        except Exception:
            return False

    def get_capabilities(self) -> DriverCapabilities:
        return DriverCapabilities(
            supports_subscription=False,
            supports_write=True,
            supports_browse=False,
            max_concurrent_reads=4,
            protocols=["fins"],
        )

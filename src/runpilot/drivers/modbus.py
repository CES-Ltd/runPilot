"""Modbus TCP + RTU driver — pymodbus 3.x async.

RTU: set driver=modbus_rtu, host=/dev/ttyUSB0; baudrate/parity/stopbits in
extra. One DeviceConfig per serial port.
# ponytail: multi-drop (several unit_ids sharing one RS-485 bus) needs a
# shared client — add when a second unit_id on one port shows up.
"""

from __future__ import annotations

import itertools
import struct
from dataclasses import dataclass, field
from typing import Any

from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

from runpilot.config.schema import ByteOrder, DeviceConfig, DriverType, TagConfig
from runpilot.drivers.base import (
    ConnectionState,
    DriverCapabilities,
    Quality,
    TagReading,
)

_seq = itertools.count(1)


def _parse_address(address: str) -> tuple[int, int]:
    """Parse Modbus address string → (function_code, zero-based offset).

    40001–49999 → (3, offset)  holding registers
    30001–39999 → (4, offset)  input registers
    10001–19999 → (2, offset)  discrete inputs
    00001–09999 → (1, offset)  coils
    """
    n = int(address)
    if 40001 <= n <= 49999:
        return 3, n - 40001
    if 30001 <= n <= 39999:
        return 4, n - 30001
    if 10001 <= n <= 19999:
        return 2, n - 10001
    if 1 <= n <= 9999:
        return 1, n - 1
    raise ValueError(f"Invalid Modbus address: {address}")


def _reg_count(data_type: str) -> int:
    return 2 if data_type in ("float32", "int32", "uint32") else 1


def _decode_registers(regs: list[int], data_type: str, byte_order: ByteOrder) -> Any:
    """Decode raw Modbus register(s) to a Python value."""
    if not regs:
        return 0
    if data_type == "bool":
        return bool(regs[0])
    if data_type == "uint16":
        return regs[0]
    if data_type == "int16":
        v = regs[0]
        return v - 65536 if v >= 32768 else v

    # 32-bit: two registers
    if len(regs) < 2:
        return 0

    hi, lo = regs[0], regs[1]
    # ponytail: word-swap swaps hi/lo word; byte-swap reverses bytes within each word
    if byte_order in (ByteOrder.big_word_swap, ByteOrder.little_word_swap):
        hi, lo = lo, hi

    raw = struct.pack(">HH", hi, lo)
    if byte_order in (ByteOrder.little, ByteOrder.little_word_swap):
        raw = bytes([raw[1], raw[0], raw[3], raw[2]])

    if data_type == "float32":
        return struct.unpack(">f", raw)[0]
    if data_type == "int32":
        return struct.unpack(">i", raw)[0]
    return struct.unpack(">I", raw)[0]  # uint32


@dataclass
class _RegBatch:
    fc: int
    start: int
    count: int
    # (tag_id, tag, reg_offset)
    entries: list[tuple[str, TagConfig, int]] = field(default_factory=list)


def _build_batches(tags: list[tuple[str, TagConfig]], gap: int = 10) -> list[_RegBatch]:
    """Merge contiguous register reads (gap ≤ gap registers) into single round-trips.

    Bit addresses (FC 1/2) are never batched — each is its own read.
    """
    reg_groups: dict[int, list[tuple[str, TagConfig, int]]] = {}
    batches: list[_RegBatch] = []

    for tag_id, tag in tags:
        fc, offset = _parse_address(tag.address)
        if fc in (1, 2):
            batches.append(_RegBatch(fc, offset, 1, [(tag_id, tag, offset)]))
        else:
            reg_groups.setdefault(fc, []).append((tag_id, tag, offset))

    for fc, items in reg_groups.items():
        items.sort(key=lambda x: x[2])
        current: list[tuple[str, TagConfig, int]] = []
        b_start = b_end = 0

        for tag_id, tag, offset in items:
            size = _reg_count(tag.data_type)
            if not current:
                current, b_start, b_end = [(tag_id, tag, offset)], offset, offset + size
            elif offset <= b_end + gap:
                current.append((tag_id, tag, offset))
                b_end = max(b_end, offset + size)
            else:
                batches.append(_RegBatch(fc, b_start, b_end - b_start, current))
                current, b_start, b_end = [(tag_id, tag, offset)], offset, offset + size

        if current:
            batches.append(_RegBatch(fc, b_start, b_end - b_start, current))

    return batches


class ModbusDriver:
    def __init__(self, config: DeviceConfig) -> None:
        self._config = config
        self._client: AsyncModbusTcpClient | None = None
        self._state = ConnectionState.INIT
        self._tags: dict[str, TagConfig] = {
            t.name: t for g in config.poll_groups for t in g.tags
        }
        self._unit: int = config.extra.get("unit_id", 1)

    @property
    def device_id(self) -> str:
        return self._config.id

    @property
    def state(self) -> ConnectionState:
        return self._state

    async def connect(self) -> None:
        self._state = ConnectionState.CONNECTING
        if self._config.driver == DriverType.modbus_rtu:
            from pymodbus.client import AsyncModbusSerialClient

            extra = self._config.extra
            self._client = AsyncModbusSerialClient(
                port=self._config.host,  # serial device path, e.g. /dev/ttyUSB0
                baudrate=extra.get("baudrate", 9600),
                parity=extra.get("parity", "N"),
                stopbits=extra.get("stopbits", 1),
                bytesize=extra.get("bytesize", 8),
            )
        else:
            self._client = AsyncModbusTcpClient(
                self._config.host, port=self._config.port
            )
        ok = await self._client.connect()
        if ok:
            self._state = ConnectionState.CONNECTED
        else:
            self._state = ConnectionState.DISCONNECTED
            raise ConnectionError(
                f"Modbus connect failed: {self._config.host}:{self._config.port}"
            )

    async def disconnect(self) -> None:
        if self._client:
            self._client.close()
            self._client = None
        self._state = ConnectionState.DISCONNECTED

    async def read_tags(self, tag_ids: list[str]) -> list[TagReading]:
        if self._state != ConnectionState.CONNECTED or not self._client:
            return [self._bad(tid) for tid in tag_ids]

        known = [(tid, self._tags[tid]) for tid in tag_ids if tid in self._tags]
        unknown = [tid for tid in tag_ids if tid not in self._tags]

        readings: dict[str, TagReading] = {}
        for batch in _build_batches(known):
            readings.update(await self._exec_batch(batch))
        for tid in unknown:
            readings[tid] = self._bad(tid)

        return [readings.get(tid, self._bad(tid)) for tid in tag_ids]

    async def _exec_batch(self, batch: _RegBatch) -> dict[str, TagReading]:
        assert self._client is not None
        try:
            if batch.fc in (1, 2):
                tag_id, tag, offset = batch.entries[0]
                if batch.fc == 1:
                    resp = await self._client.read_coils(
                        offset, count=1, slave=self._unit
                    )
                else:
                    resp = await self._client.read_discrete_inputs(
                        offset, count=1, slave=self._unit
                    )
                if resp.isError():
                    return {tag_id: self._bad(tag_id)}
                raw: Any = bool(resp.bits[0])
                return {tag_id: self._reading(tag_id, tag, raw, raw)}

            if batch.fc == 3:
                resp = await self._client.read_holding_registers(
                    batch.start, count=batch.count, slave=self._unit
                )
            else:
                resp = await self._client.read_input_registers(
                    batch.start, count=batch.count, slave=self._unit
                )
            if resp.isError():
                return {tid: self._bad(tid) for tid, _, _ in batch.entries}

            regs = list(resp.registers)
            result: dict[str, TagReading] = {}
            for tag_id, tag, offset in batch.entries:
                rel = offset - batch.start
                count = _reg_count(tag.data_type)
                raw_val = _decode_registers(
                    regs[rel : rel + count], tag.data_type, self._config.byte_order
                )
                result[tag_id] = self._reading(tag_id, tag, raw_val, raw_val)
            return result

        except (ModbusException, Exception):
            return {tid: self._bad(tid) for tid, _, _ in batch.entries}

    def _reading(
        self, tag_id: str, tag: TagConfig, raw: Any, raw_value: Any
    ) -> TagReading:
        value = (
            raw * tag.scale_factor + tag.scale_offset
            if isinstance(raw, (int, float))
            else raw
        )
        return TagReading.now(
            tag_id=tag_id,
            value=value,
            raw_value=raw_value,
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
        fc, offset = _parse_address(tag.address)
        if fc == 1:
            await self._client.write_coil(offset, bool(value), slave=self._unit)
        elif fc == 3:
            if tag.scale_factor == 0:
                raise ValueError(f"Tag {tag_id!r} has scale_factor=0")
            raw = int((value - tag.scale_offset) / tag.scale_factor)
            size = _reg_count(tag.data_type)
            if size == 1:
                await self._client.write_register(
                    offset, raw, slave=self._unit
                )
            else:
                fmt = ">f" if tag.data_type == "float32" else ">i"
                packed = struct.pack(fmt, raw)
                hi, lo = struct.unpack(">HH", packed)
                await self._client.write_registers(
                    offset, [hi, lo], slave=self._unit
                )
        else:
            raise ValueError(f"Cannot write to FC{fc}")

    async def subscribe(self, tag_ids: list[str], callback: Any) -> None:
        raise NotImplementedError("Modbus TCP is poll-only; use DriverManager polling")

    async def health_check(self) -> bool:
        if not self._client or self._state != ConnectionState.CONNECTED:
            return False
        return bool(getattr(self._client, "connected", True))

    def get_capabilities(self) -> DriverCapabilities:
        return DriverCapabilities(
            supports_subscription=False,
            supports_write=True,
            supports_browse=False,
            max_concurrent_reads=1
            if self._config.driver == DriverType.modbus_rtu
            else 4,
            protocols=[self._config.driver.value],
        )

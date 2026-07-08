"""Tests for S7, EtherNet/IP, MELSEC, and FINS drivers."""

from __future__ import annotations

import asyncio
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from runpilot.config.schema import DeviceConfig
from runpilot.drivers.base import ConnectionState, PLCDriver, Quality
from runpilot.drivers.ethernet_ip import EtherNetIPDriver
from runpilot.drivers.fins import FinsDriver
from runpilot.drivers.fins import _parse_address as fins_parse
from runpilot.drivers.melsec import MelsecDriver, _is_bit_device
from runpilot.drivers.s7 import S7Driver


def _dev(driver: str, tags: list[dict], **kw) -> DeviceConfig:
    return DeviceConfig(
        id="d1", name="Dev", driver=driver, host="127.0.0.1",
        poll_groups=[{"name": "g", "interval_ms": 1000, "tags": tags}], **kw,
    )


# ── S7 ──────────────────────────────────────────────────────────────

S7_TAGS = [
    {"name": "temp", "address": "DB1,R40", "scale_factor": 2.0},
    {"name": "run", "address": "M54.4", "data_type": "bool"},
]


def test_s7_conformance():
    assert isinstance(S7Driver(_dev("s7", S7_TAGS)), PLCDriver)


async def test_s7_read_per_tag_results():
    d = S7Driver(_dev("s7", S7_TAGS))
    client = AsyncMock()
    client.read_detailed.return_value = [
        SimpleNamespace(success=True, value=10.0, error=None),
        SimpleNamespace(success=False, value=None, error="area error"),
    ]
    d._client = client
    d._state = ConnectionState.CONNECTED
    temp, run = await d.read_tags(["temp", "run"])
    assert temp.value == 20.0 and temp.quality == Quality.GOOD
    assert run.quality == Quality.BAD
    client.read_detailed.assert_awaited_once_with(["DB1,R40", "M54.4"])


async def test_s7_disconnected_all_bad():
    d = S7Driver(_dev("s7", S7_TAGS))
    readings = await d.read_tags(["temp", "run", "ghost"])
    assert all(r.quality == Quality.BAD for r in readings)


async def test_s7_read_error_flips_state():
    d = S7Driver(_dev("s7", S7_TAGS))
    client = AsyncMock()
    client.read_detailed.side_effect = OSError("socket closed")
    d._client = client
    d._state = ConnectionState.CONNECTED
    readings = await d.read_tags(["temp"])
    assert readings[0].quality == Quality.BAD
    assert d.state == ConnectionState.DISCONNECTED


# ── EtherNet/IP ─────────────────────────────────────────────────────

EIP_TAGS = [
    {"name": "counter", "address": "Program:Main.Counter", "data_type": "int32"},
    {"name": "speed", "address": "MotorSpeed", "scale_factor": 0.1},
]


def test_eip_conformance():
    assert isinstance(EtherNetIPDriver(_dev("ethernet_ip", EIP_TAGS)), PLCDriver)


async def test_eip_read_per_tag_errors():
    d = EtherNetIPDriver(_dev("ethernet_ip", EIP_TAGS))
    plc = MagicMock()
    plc.read.return_value = [
        SimpleNamespace(tag="Program:Main.Counter", value=42, type="DINT", error=None),
        SimpleNamespace(tag="MotorSpeed", value=None, type=None, error="tag not found"),
    ]
    d._plc = plc
    d._state = ConnectionState.CONNECTED
    counter, speed = await d.read_tags(["counter", "speed"])
    assert counter.value == 42 and counter.quality == Quality.GOOD
    assert speed.quality == Quality.BAD


async def test_eip_single_tag_result_not_list():
    d = EtherNetIPDriver(_dev("ethernet_ip", EIP_TAGS))
    plc = MagicMock()
    plc.read.return_value = SimpleNamespace(
        tag="MotorSpeed", value=100.0, type="REAL", error=None
    )
    d._plc = plc
    d._state = ConnectionState.CONNECTED
    (speed,) = await d.read_tags(["speed"])
    assert speed.value == 10.0  # scale 0.1


# ── MELSEC ──────────────────────────────────────────────────────────

MELSEC_TAGS = [
    {"name": "count", "address": "D100", "data_type": "uint16"},
    {"name": "flow", "address": "D200", "data_type": "float32"},
    {"name": "run", "address": "M100", "data_type": "bool"},
]


def test_melsec_bit_device_detection():
    assert _is_bit_device("M100") and _is_bit_device("X10")
    assert not _is_bit_device("D100") and not _is_bit_device("SD210")


def test_melsec_invalid_address_rejected():
    with pytest.raises(ValueError, match="Invalid MELSEC"):
        MelsecDriver(_dev(
            "melsec", [{"name": "x", "address": "not an address"}], port=5007,
        ))


def test_melsec_conformance():
    assert isinstance(
        MelsecDriver(_dev("melsec", MELSEC_TAGS, port=5007)), PLCDriver
    )


async def test_melsec_read_words_dwords_bits():
    d = MelsecDriver(_dev("melsec", MELSEC_TAGS, port=5007))
    plc = MagicMock()
    # float32 1.5 → bits 0x3FC00000 → dword int (low word first from PLC)
    dword = struct.unpack("<i", struct.pack("<f", 1.5))[0]
    plc.randomread.return_value = ([123], [dword])
    plc.batchread_bitunits.return_value = [1]
    d._plc = plc
    d._state = ConnectionState.CONNECTED
    count, flow, run = await d.read_tags(["count", "flow", "run"])
    assert count.value == 123
    assert flow.value == pytest.approx(1.5)
    assert run.value is True
    plc.randomread.assert_called_once_with(["D100"], ["D200"])


# ── FINS (UDP loopback — no mocks) ─────────────────────────────────

def test_fins_address_parse():
    assert fins_parse("DM100") == (0x82, 100)
    assert fins_parse("D100") == (0x82, 100)
    assert fins_parse("CIO50") == (0xB0, 50)
    with pytest.raises(ValueError):
        fins_parse("ZZ1")


class _FakePlc(asyncio.DatagramProtocol):
    """Replies to FINS memory-area reads with incrementing word values."""

    def __init__(self) -> None:
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        count = struct.unpack(">H", data[16:18])[0]
        payload = struct.pack(f">{count}H", *range(1, count + 1))
        # echo header (sid preserved) + command + end code 0x0000 + data
        self.transport.sendto(data[:10] + data[10:12] + b"\x00\x00" + payload, addr)


FINS_TAGS = [
    {"name": "level", "address": "DM100", "data_type": "uint16", "scale_factor": 10.0},
    {"name": "total", "address": "D200", "data_type": "uint32"},
]


async def test_fins_roundtrip_loopback():
    loop = asyncio.get_running_loop()
    server_transport, _ = await loop.create_datagram_endpoint(
        _FakePlc, local_addr=("127.0.0.1", 0)
    )
    port = server_transport.get_extra_info("sockname")[1]

    d = FinsDriver(_dev("fins", FINS_TAGS, port=port))
    await d.connect()
    assert d.state == ConnectionState.CONNECTED
    level, total = await d.read_tags(["level", "total"])
    assert level.value == 10.0  # word 1 * scale 10
    assert level.quality == Quality.GOOD
    # words [1, 2] low-word-first → 2 << 16 | 1
    assert total.raw_value == (2 << 16) | 1
    await d.disconnect()
    server_transport.close()


async def test_fins_timeout_is_connect_error():
    d = FinsDriver(_dev("fins", FINS_TAGS, extra={"timeout_s": 0.1}, port=1))
    with pytest.raises(ConnectionError):
        await d.connect()
    assert d.state == ConnectionState.DISCONNECTED


def test_fins_conformance():
    assert isinstance(FinsDriver(_dev("fins", FINS_TAGS)), PLCDriver)


def test_fins_da1_defaults_to_last_octet():
    d = FinsDriver(DeviceConfig(
        id="f1", name="F", driver="fins", host="192.168.1.77",
    ))
    assert d._da1 == 77

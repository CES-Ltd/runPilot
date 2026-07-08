"""Driver layer tests — mock PLC connections, test logic not hardware."""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from runpilot.config.schema import (
    ByteOrder,
    DeviceConfig,
    DriverType,
    PollGroup,
    TagConfig,
)
from runpilot.drivers.base import (
    ConnectionState,
    PLCDriver,
    Quality,
)
from runpilot.drivers.modbus import (
    ModbusDriver,
    _build_batches,
    _decode_registers,
    _parse_address,
)
from runpilot.drivers.opcua import OpcUaDriver

# ── helpers ───────────────────────────────────────────────────────────────────


def modbus_config(**extra_tags: Any) -> DeviceConfig:
    tags = [
        TagConfig(
            name="speed", address="40001",
            data_type="uint16", scale_factor=0.1, unit="mm/s",
        ),
        TagConfig(name="temp", address="40002", data_type="uint16", unit="°C"),
        TagConfig(name="pressure", address="40010", data_type="float32", unit="bar"),
        TagConfig(name="coil1", address="00001", data_type="bool"),
        TagConfig(name="din1", address="10001", data_type="bool"),
    ]
    return DeviceConfig(
        id="plc-test",
        name="Test PLC",
        driver=DriverType.modbus_tcp,
        host="localhost",
        port=502,
        poll_groups=[PollGroup(name="default", interval_ms=1000, tags=tags)],
    )


def opcua_config() -> DeviceConfig:
    return DeviceConfig(
        id="opc-test",
        name="Test OPC",
        driver=DriverType.opcua,
        host="localhost",
        port=4840,
        poll_groups=[
            PollGroup(
                name="fast",
                interval_ms=500,
                tags=[TagConfig(
                    name="motor_speed",
                    address="ns=2;s=Motor.Speed", unit="rpm",
                )],
            )
        ],
    )


def mock_modbus_client(
    registers: list[int] | None = None,
    bits: list[bool] | None = None,
    error: bool = False,
) -> MagicMock:
    resp = MagicMock()
    resp.isError.return_value = error
    resp.registers = registers or []
    resp.bits = bits or []

    client = MagicMock()
    client.connect = AsyncMock(return_value=True)
    client.close = MagicMock()
    client.connected = True
    client.read_holding_registers = AsyncMock(return_value=resp)
    client.read_input_registers = AsyncMock(return_value=resp)
    client.read_coils = AsyncMock(return_value=resp)
    client.read_discrete_inputs = AsyncMock(return_value=resp)
    return client


# ── address parsing ───────────────────────────────────────────────────────────


def test_parse_address_holding_register():
    assert _parse_address("40001") == (3, 0)
    assert _parse_address("40100") == (3, 99)


def test_parse_address_input_register():
    assert _parse_address("30001") == (4, 0)
    assert _parse_address("30050") == (4, 49)


def test_parse_address_discrete_input():
    assert _parse_address("10001") == (2, 0)
    assert _parse_address("10005") == (2, 4)


def test_parse_address_coil():
    assert _parse_address("00001") == (1, 0)
    assert _parse_address("1") == (1, 0)


# ── register decode ───────────────────────────────────────────────────────────


def test_decode_uint16():
    assert _decode_registers([1234], "uint16", ByteOrder.big) == 1234


def test_decode_int16_negative():
    assert _decode_registers([0xFFFF], "int16", ByteOrder.big) == -1
    assert _decode_registers([0x8000], "int16", ByteOrder.big) == -32768


def test_decode_float32_big_endian():
    import struct
    raw = struct.pack(">f", 3.14)
    hi, lo = struct.unpack(">HH", raw)
    result = _decode_registers([hi, lo], "float32", ByteOrder.big)
    assert abs(result - 3.14) < 0.001


def test_decode_registers_empty():
    assert _decode_registers([], "uint16", ByteOrder.big) == 0


def test_decode_bool():
    assert _decode_registers([1], "bool", ByteOrder.big) is True
    assert _decode_registers([0], "bool", ByteOrder.big) is False


# ── register grouping ─────────────────────────────────────────────────────────


def test_build_batches_merges_contiguous():
    tags = [
        ("speed", TagConfig(name="speed", address="40001", data_type="uint16")),
        ("temp", TagConfig(name="temp", address="40002", data_type="uint16")),
    ]
    batches = _build_batches(tags, gap=0)
    reg_batches = [b for b in batches if b.fc == 3]
    # Both should merge into one batch
    assert len(reg_batches) == 1
    assert reg_batches[0].start == 0
    assert reg_batches[0].count == 2
    assert len(reg_batches[0].entries) == 2


def test_build_batches_splits_distant():
    tags = [
        ("a", TagConfig(name="a", address="40001", data_type="uint16")),
        ("b", TagConfig(
            name="b", address="40100", data_type="uint16",
        )),  # 99 registers gap
    ]
    batches = _build_batches(tags, gap=10)
    reg_batches = [b for b in batches if b.fc == 3]
    assert len(reg_batches) == 2


def test_build_batches_separates_bit_reads():
    tags = [
        ("coil", TagConfig(name="coil", address="00001", data_type="bool")),
        ("hold", TagConfig(name="hold", address="40001", data_type="uint16")),
    ]
    batches = _build_batches(tags)
    fcs = [b.fc for b in batches]
    assert 1 in fcs
    assert 3 in fcs


def test_build_batches_float32_spans_two_registers():
    tags = [
        ("p", TagConfig(
            name="p", address="40001", data_type="float32",
        )),  # uses regs 0+1
        ("q", TagConfig(
            name="q", address="40003", data_type="uint16",
        )),  # reg 2
    ]
    batches = _build_batches(tags, gap=0)
    reg_batches = [b for b in batches if b.fc == 3]
    assert len(reg_batches) == 1
    assert reg_batches[0].count == 3  # 2 for float + 1 for uint16


# ── modbus driver ─────────────────────────────────────────────────────────────


async def test_modbus_read_tags_scaling():
    cfg = modbus_config()
    driver = ModbusDriver(cfg)
    mock_client = mock_modbus_client(registers=[1000, 500])

    with patch(
        "runpilot.drivers.modbus.AsyncModbusTcpClient",
        return_value=mock_client,
    ):
        await driver.connect()
        readings = await driver.read_tags(["speed"])

    assert readings[0].quality == Quality.GOOD
    assert abs(readings[0].value - 100.0) < 1e-6  # 1000 * 0.1
    assert readings[0].raw_value == 1000
    assert readings[0].unit == "mm/s"
    assert isinstance(readings[0].sequence, int)


async def test_modbus_read_tags_comm_error_returns_bad():
    cfg = modbus_config()
    driver = ModbusDriver(cfg)
    mock_client = mock_modbus_client(error=True)

    with patch(
        "runpilot.drivers.modbus.AsyncModbusTcpClient",
        return_value=mock_client,
    ):
        await driver.connect()
        readings = await driver.read_tags(["speed"])

    assert readings[0].quality == Quality.BAD
    assert readings[0].value is None


async def test_modbus_disconnected_returns_bad():
    cfg = modbus_config()
    driver = ModbusDriver(cfg)
    # Never connect — state is INIT
    readings = await driver.read_tags(["speed"])
    assert all(r.quality == Quality.BAD for r in readings)


async def test_modbus_connect_failure_raises():
    cfg = modbus_config()
    driver = ModbusDriver(cfg)
    mock_client = MagicMock()
    mock_client.connect = AsyncMock(return_value=False)

    with patch(
        "runpilot.drivers.modbus.AsyncModbusTcpClient",
        return_value=mock_client,
    ):
        with pytest.raises(ConnectionError):
            await driver.connect()

    assert driver.state == ConnectionState.DISCONNECTED


async def test_modbus_health_check_uses_connected_attr():
    cfg = modbus_config()
    driver = ModbusDriver(cfg)
    mock_client = mock_modbus_client()
    mock_client.connected = True

    with patch(
        "runpilot.drivers.modbus.AsyncModbusTcpClient",
        return_value=mock_client,
    ):
        await driver.connect()
        assert await driver.health_check() is True

    mock_client.connected = False
    assert await driver.health_check() is False


# ── OPC-UA driver ─────────────────────────────────────────────────────────────


def test_opcua_driver_is_plc_driver():
    assert isinstance(OpcUaDriver(opcua_config()), PLCDriver)


def test_modbus_driver_is_plc_driver():
    assert isinstance(ModbusDriver(modbus_config()), PLCDriver)


async def test_opcua_bad_readings_when_disconnected():
    driver = OpcUaDriver(opcua_config())
    readings = await driver.read_tags(["motor_speed"])
    assert readings[0].quality == Quality.BAD


async def test_opcua_connect_and_poll():
    """OPC-UA polling path (subscription setup fails → fallback to direct reads)."""
    cfg = opcua_config()
    driver = OpcUaDriver(cfg)

    dv = MagicMock()
    dv.Value.Value = 1500.0
    dv.StatusCode.is_good.return_value = True

    mock_node = MagicMock()
    mock_node.nodeid.to_string.return_value = "ns=2;s=Motor.Speed"
    mock_node.read_data_value = AsyncMock(return_value=dv)

    mock_client = MagicMock()
    mock_client.connect = AsyncMock()
    mock_client.disconnect = AsyncMock()
    mock_client.get_node = MagicMock(return_value=mock_node)
    mock_client.get_namespace_array = AsyncMock(return_value=[])
    # Subscription setup fails → falls back to polling
    mock_client.create_subscription = AsyncMock(
        side_effect=Exception("sub unavailable"),
    )

    with patch("runpilot.drivers.opcua.asyncua.Client", return_value=mock_client):
        await driver.connect()
        assert driver.state == ConnectionState.CONNECTED
        assert not driver._sub_active  # subscription failed → polling mode

        readings = await driver.read_tags(["motor_speed"])
        assert readings[0].quality == Quality.GOOD
        assert readings[0].value == pytest.approx(1500.0)

        await driver.disconnect()
        assert driver.state == ConnectionState.DISCONNECTED


# ── data normalisation ────────────────────────────────────────────────────────


async def test_scale_factor_and_offset():
    tags = [TagConfig(
        name="t", address="40001", data_type="uint16",
        scale_factor=2.0, scale_offset=10.0,
    )]
    cfg = DeviceConfig(
        id="x", name="X", driver=DriverType.modbus_tcp, host="h", port=502,
        poll_groups=[PollGroup(name="g", interval_ms=1000, tags=tags)],
    )
    driver = ModbusDriver(cfg)
    mock_client = mock_modbus_client(registers=[5])

    with patch(
        "runpilot.drivers.modbus.AsyncModbusTcpClient",
        return_value=mock_client,
    ):
        await driver.connect()
        readings = await driver.read_tags(["t"])

    # value = 5 * 2.0 + 10.0 = 20.0
    assert readings[0].value == pytest.approx(20.0)
    assert readings[0].raw_value == 5


async def test_exception_during_read_returns_bad():
    cfg = modbus_config()
    driver = ModbusDriver(cfg)
    mock_client = mock_modbus_client()
    mock_client.read_holding_registers = AsyncMock(
        side_effect=Exception("network error"),
    )

    with patch(
        "runpilot.drivers.modbus.AsyncModbusTcpClient",
        return_value=mock_client,
    ):
        await driver.connect()
        readings = await driver.read_tags(["speed"])

    assert readings[0].quality == Quality.BAD


# ── manager backoff ───────────────────────────────────────────────────────────


def test_backoff_exponential_with_cap():
    from runpilot.config.schema import RunPilotConfig
    from runpilot.drivers.manager import DriverManager

    manager = DriverManager(RunPilotConfig())
    with patch("random.uniform", return_value=0.0):
        assert manager._calc_backoff("d") == pytest.approx(1.0)   # 1 * 2^0
        assert manager._calc_backoff("d") == pytest.approx(2.0)   # 1 * 2^1
        assert manager._calc_backoff("d") == pytest.approx(4.0)   # 1 * 2^2
        assert manager._calc_backoff("d") == pytest.approx(8.0)
        assert manager._calc_backoff("d") == pytest.approx(16.0)
        assert manager._calc_backoff("d") == pytest.approx(32.0)
        assert manager._calc_backoff("d") == pytest.approx(60.0)  # capped
        assert manager._calc_backoff("d") == pytest.approx(60.0)  # stays capped


def test_backoff_jitter_range():
    from runpilot.config.schema import RunPilotConfig
    from runpilot.drivers.manager import DriverManager

    manager = DriverManager(RunPilotConfig())
    # Fresh device ID per call → always attempt 0 → base = 1.0, jitter ±25%
    samples = [manager._calc_backoff(f"d_{i}") for i in range(50)]
    assert all(0.75 <= s <= 1.25 for s in samples)


# ── manager lifecycle ─────────────────────────────────────────────────────────


async def test_manager_start_stop_empty():
    from runpilot.config.schema import RunPilotConfig
    from runpilot.drivers.manager import DriverManager

    manager = DriverManager(RunPilotConfig())
    await manager.start()
    assert manager._running
    await manager.stop()
    assert not manager._running
    assert len(manager._drivers) == 0

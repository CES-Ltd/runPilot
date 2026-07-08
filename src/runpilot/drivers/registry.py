"""Driver registry — maps DriverType to lazily-imported driver classes."""

from __future__ import annotations

import importlib

from runpilot.config.schema import DeviceConfig, DriverType
from runpilot.drivers.base import PLCDriver

# DriverType -> (module, class_name, pip_hint)
DRIVER_REGISTRY: dict[DriverType, tuple[str, str, str]] = {
    DriverType.opcua: ("runpilot.drivers.opcua", "OpcUaDriver", "asyncua"),
    DriverType.modbus_tcp: ("runpilot.drivers.modbus", "ModbusDriver", "pymodbus"),
    DriverType.modbus_rtu: (
        "runpilot.drivers.modbus", "ModbusDriver", "pymodbus[serial]",
    ),
    DriverType.s7: ("runpilot.drivers.s7", "S7Driver", "pyS7"),
    DriverType.ethernet_ip: (
        "runpilot.drivers.ethernet_ip", "EtherNetIPDriver", "pycomm3",
    ),
    DriverType.melsec: ("runpilot.drivers.melsec", "MelsecDriver", "pymcprotocol"),
    DriverType.fins: ("runpilot.drivers.fins", "FinsDriver", ""),  # stdlib only
    DriverType.mqtt: ("runpilot.drivers.mqtt", "MqttDriver", "aiomqtt"),
}


def make_driver(dev: DeviceConfig) -> PLCDriver:
    entry = DRIVER_REGISTRY.get(dev.driver)
    if entry is None:
        raise NotImplementedError(f"Driver not implemented: {dev.driver}")
    module, cls, hint = entry
    try:
        mod = importlib.import_module(module)
    except ImportError as exc:
        raise RuntimeError(
            f"Driver '{dev.driver.value}' needs a missing dependency "
            f"({exc.name}). Install with: pip install '{hint}'"
        ) from exc
    return getattr(mod, cls)(dev)

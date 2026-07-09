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


# Per-driver connection fields for the device-management UI (the same
# knowledge documented as YAML comments, now machine-readable). `extra.*`
# names land in DeviceConfig.extra.
_COMMON = [
    {"name": "host", "type": "string", "required": True,
     "description": "IP / hostname (serial device path for modbus_rtu)"},
    {"name": "port", "type": "number",
     "description": "blank = protocol default"},
]
DRIVER_FIELD_SCHEMAS: dict[str, dict] = {
    "opcua": {
        "label": "OPC-UA", "address_hint": "ns=2;s=Motor.Speed",
        "fields": _COMMON + [
            {"name": "opcua_security_policy", "type": "string",
             "description": "e.g. Basic256Sha256 (blank = none)"},
        ],
    },
    "modbus_tcp": {
        "label": "Modbus TCP", "address_hint": "40001 / 30001 / 10001 / 00001",
        "fields": _COMMON + [
            {"name": "byte_order", "type": "select",
             "options": ["big", "little", "big_word_swap", "little_word_swap"],
             "default": "big"},
            {"name": "extra.unit_id", "type": "number", "default": 1},
            {"name": "extra.write_enabled", "type": "select",
             "options": ["false", "true"], "default": "false"},
        ],
    },
    "modbus_rtu": {
        "label": "Modbus RTU (serial)", "address_hint": "40001",
        "fields": [
            {"name": "host", "type": "string", "required": True,
             "description": "serial device, e.g. /dev/ttyUSB0"},
            {"name": "byte_order", "type": "select",
             "options": ["big", "little", "big_word_swap", "little_word_swap"],
             "default": "big"},
            {"name": "extra.baudrate", "type": "number", "default": 9600},
            {"name": "extra.parity", "type": "select",
             "options": ["N", "E", "O"], "default": "N"},
            {"name": "extra.stopbits", "type": "number", "default": 1},
            {"name": "extra.unit_id", "type": "number", "default": 1},
        ],
    },
    "s7": {
        "label": "Siemens S7", "address_hint": "DB1,R40 / DB1,X0.3 / M10",
        "fields": _COMMON + [
            {"name": "extra.rack", "type": "number", "default": 0},
            {"name": "extra.slot", "type": "number", "default": 1},
        ],
    },
    "ethernet_ip": {
        "label": "EtherNet/IP (Allen-Bradley)",
        "address_hint": "Program:Main.Counter / MyTag",
        "fields": _COMMON + [
            {"name": "extra.slot", "type": "number", "default": 0},
            {"name": "extra.micro800", "type": "select",
             "options": ["false", "true"], "default": "false"},
        ],
    },
    "melsec": {
        "label": "Mitsubishi MELSEC", "address_hint": "D100 / M100 / X10",
        "fields": _COMMON + [
            {"name": "extra.plctype", "type": "select",
             "options": ["Q", "L", "QnA", "iQ-R", "iQ-L"], "default": "Q"},
            {"name": "extra.commtype", "type": "select",
             "options": ["binary", "ascii"], "default": "binary"},
        ],
    },
    "fins": {
        "label": "Omron FINS", "address_hint": "DM100 / CIO50 / W10",
        "fields": _COMMON + [
            {"name": "extra.da1", "type": "number",
             "description": "PLC node (default: last IP octet)"},
            {"name": "extra.timeout_s", "type": "number", "default": 2.0},
        ],
    },
    "mqtt": {
        "label": "MQTT ingest",
        "address_hint": "factory/line1/temp or topic:$.payload.path",
        "fields": _COMMON + [
            {"name": "extra.username", "type": "string"},
            {"name": "extra.password", "type": "string"},
            {"name": "extra.qos", "type": "number", "default": 0},
            {"name": "extra.tls", "type": "select",
             "options": ["false", "true"], "default": "false"},
        ],
    },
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

"""Tests for the driver registry."""

from __future__ import annotations

import pytest

from runpilot.config.schema import DeviceConfig, DriverType
from runpilot.drivers import registry
from runpilot.drivers.registry import DRIVER_REGISTRY, make_driver


def _dev(driver: str, **kw) -> DeviceConfig:
    return DeviceConfig(
        id="d1", name="Dev", driver=driver, host="127.0.0.1", **kw
    )


def test_all_driver_types_registered():
    assert set(DRIVER_REGISTRY) == set(DriverType)


def test_make_existing_drivers():
    from runpilot.drivers.modbus import ModbusDriver
    from runpilot.drivers.opcua import OpcUaDriver

    assert isinstance(make_driver(_dev("modbus_tcp")), ModbusDriver)
    assert isinstance(make_driver(_dev("opcua")), OpcUaDriver)


def test_default_ports():
    assert _dev("modbus_tcp").port == 502
    assert _dev("s7").port == 102
    assert _dev("opcua", port=14840).port == 14840  # explicit wins


def test_melsec_requires_port():
    with pytest.raises(ValueError, match="GX Works"):
        _dev("melsec")
    assert _dev("melsec", port=5007).port == 5007


def test_missing_dependency_hint(monkeypatch):
    def _boom(name):
        raise ImportError("no module", name="pycomm3")

    monkeypatch.setattr(registry.importlib, "import_module", _boom)
    with pytest.raises(RuntimeError, match="pip install 'pycomm3'"):
        make_driver(_dev("ethernet_ip"))

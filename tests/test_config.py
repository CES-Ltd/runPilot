"""Smoke tests for config loading and validation."""

import tempfile

import pytest

from runpilot.config.schema import RunPilotConfig, load_config


def test_empty_config_has_defaults():
    cfg = RunPilotConfig()
    assert cfg.devices == []
    assert cfg.ai.llm.provider.value == "litellm"
    assert cfg.security.plc_write_enabled is False


def test_load_sample_config():
    cfg = load_config("config/runpilot.yaml")
    assert len(cfg.devices) == 2
    assert cfg.devices[0].driver.value == "opcua"
    assert cfg.devices[1].driver.value == "modbus_tcp"
    assert len(cfg.connectors) == 2
    assert len(cfg.workflows) == 1


def test_duplicate_device_ids_rejected():
    with pytest.raises(ValueError, match="Duplicate device ids"):
        RunPilotConfig(devices=[
            {"id": "dup", "name": "A", "driver": "opcua", "host": "x", "port": 4840},
            {"id": "dup", "name": "B", "driver": "opcua", "host": "y", "port": 4840},
        ])


def test_missing_file_raises():
    with pytest.raises(FileNotFoundError):
        load_config("/nonexistent/path.yaml")


def test_invalid_yaml_raises():
    with tempfile.NamedTemporaryFile(suffix=".yaml", mode="w", delete=False) as f:
        f.write(
            "devices:\n  - id: x\n    driver: invalid_driver"
            "\n    host: h\n    port: 1"
        )
        f.flush()
        with pytest.raises(Exception):
            load_config(f.name)

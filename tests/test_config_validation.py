"""Tests for config schema validators added in security review."""

import pytest

from runpilot.config.schema import (
    ConnectorConfig,
    ConnectorType,
    MQTTConnectorConfig,
    RunPilotConfig,
    SecurityConfig,
)


def test_port_range_too_high():
    with pytest.raises(Exception):
        RunPilotConfig(devices=[
            {"id": "d1", "name": "D", "driver": "opcua", "host": "x", "port": 70000},
        ])


def test_port_range_zero():
    with pytest.raises(Exception):
        RunPilotConfig(devices=[
            {"id": "d1", "name": "D", "driver": "opcua", "host": "x", "port": 0},
        ])


def test_connector_type_missing_sub_config():
    with pytest.raises(ValueError, match="requires"):
        ConnectorConfig(id="c1", type=ConnectorType.mqtt)


def test_connector_type_with_matching_config():
    cfg = ConnectorConfig(
        id="c1", type=ConnectorType.mqtt,
        mqtt=MQTTConnectorConfig(broker="localhost"),
    )
    assert cfg.mqtt is not None


def test_tls_cert_without_key():
    with pytest.raises(ValueError, match="tls_cert and tls_key"):
        SecurityConfig(tls_cert="/path/to/cert.pem")


def test_tls_pair_both_set():
    cfg = SecurityConfig(tls_cert="/cert.pem", tls_key="/key.pem")
    assert cfg.tls_cert is not None


def test_duplicate_workflow_ids():
    with pytest.raises(ValueError, match="Duplicate workflow ids"):
        RunPilotConfig(workflows=[
            {"id": "w1", "name": "A"},
            {"id": "w1", "name": "B"},
        ])


def test_unique_workflow_ids():
    cfg = RunPilotConfig(workflows=[
        {"id": "w1", "name": "A"},
        {"id": "w2", "name": "B"},
    ])
    assert len(cfg.workflows) == 2

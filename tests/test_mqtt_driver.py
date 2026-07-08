"""Tests for the MQTT ingest driver."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from runpilot.config.schema import DeviceConfig
from runpilot.drivers.base import PLCDriver, Quality
from runpilot.drivers.mqtt import MqttDriver, _extract, _parse_address


def _dev(**extra) -> DeviceConfig:
    return DeviceConfig(
        id="mq1",
        name="MQTT Gateway",
        driver="mqtt",
        host="localhost",
        extra=extra,
        poll_groups=[{
            "name": "g",
            "interval_ms": 1000,
            "tags": [
                {"name": "temp", "address": "factory/line1:$.data.temp",
                 "poll_interval_ms": 1000, "scale_factor": 2.0},
                {"name": "running", "address": "factory/line1/state",
                 "data_type": "bool"},
            ],
        }],
    )


def test_parse_address():
    assert _parse_address("a/b") == ("a/b", [])
    assert _parse_address("a/b:$.x.0.y") == ("a/b", ["x", "0", "y"])


def test_extract_scalar_and_json():
    assert _extract(b"42.5", []) == 42.5
    assert _extract(b"true", []) is True
    assert _extract(b'{"x": [{"y": 7}]}', ["x", "0", "y"]) == 7
    with pytest.raises(Exception):
        _extract(b"not json", ["x"])


def test_protocol_conformance():
    assert isinstance(MqttDriver(_dev()), PLCDriver)


async def test_message_to_reading_with_scaling():
    d = MqttDriver(_dev())
    d._on_message("factory/line1", b'{"data": {"temp": 21.0}}')
    d._on_message("factory/line1/state", b"true")
    readings = {r.tag_id: r for r in await d.read_tags(["temp", "running"])}
    assert readings["temp"].value == 42.0  # scale_factor 2.0
    assert readings["temp"].raw_value == 21.0
    assert readings["temp"].quality == Quality.GOOD
    assert readings["running"].value is True  # bools not scaled


async def test_no_message_yet_is_bad():
    d = MqttDriver(_dev())
    (r,) = await d.read_tags(["temp"])
    assert r.quality == Quality.BAD


async def test_bad_payload_is_bad_quality():
    d = MqttDriver(_dev())
    d._on_message("factory/line1", b"not json")
    (r,) = await d.read_tags(["temp"])
    assert r.quality == Quality.BAD


async def test_stale_downgrades_to_uncertain():
    d = MqttDriver(_dev())
    d._on_message("factory/line1", b'{"data": {"temp": 21.0}}')
    raw, q, _ = d._cache["temp"]
    d._cache["temp"] = (
        raw, q, datetime.now(timezone.utc) - timedelta(seconds=60),
    )
    (r,) = await d.read_tags(["temp"])
    assert r.quality == Quality.UNCERTAIN


async def test_write_gated():
    d = MqttDriver(_dev())
    with pytest.raises(PermissionError):
        await d.write_tag("temp", 1.0)
    d2 = MqttDriver(_dev(write_enabled=True))
    with pytest.raises(ValueError):  # tag not writable
        await d2.write_tag("temp", 1.0)

"""Tests for the InfluxDB output connector."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

influxdb_mod = pytest.importorskip("runpilot.connectors.influxdb")

from runpilot.config.schema import InfluxDBConnectorConfig  # noqa: E402
from runpilot.connectors.base import ConnectorState  # noqa: E402

TOKEN_ENV = "RUNPILOT_TEST_INFLUX_TOKEN"


def _conn(**overrides):
    cfg = InfluxDBConnectorConfig(
        url="http://influx:8086",
        org="acme",
        bucket="telemetry",
        token_env=TOKEN_ENV,
        **overrides,
    )
    return influxdb_mod.InfluxDBConnector("ix1", cfg)


def _reading(value, ts=1720000000.0, tag="temp", device="d1"):
    return {"tag_id": tag, "device_id": device, "value": value,
            "timestamp": ts, "quality": "good"}


async def test_start_missing_token_env_raises(monkeypatch):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    conn = _conn()
    with pytest.raises(RuntimeError, match=TOKEN_ENV):
        await conn.start()
    assert conn.state is ConnectorState.INIT


async def test_start_builds_client_from_env_token(monkeypatch):
    monkeypatch.setenv(TOKEN_ENV, "s3cret")
    client = MagicMock()
    client_cls = MagicMock(return_value=client)
    monkeypatch.setattr(influxdb_mod, "InfluxDBClient", client_cls)
    conn = _conn()
    await conn.start()
    kwargs = client_cls.call_args.kwargs
    assert kwargs == {
        "url": "http://influx:8086", "token": "s3cret", "org": "acme",
    }
    assert (
        client.write_api.call_args.kwargs["write_options"]
        is influxdb_mod.SYNCHRONOUS
    )
    assert conn.state is ConnectorState.RUNNING
    await conn.stop()
    client.close.assert_called_once()
    assert conn.state is ConnectorState.DRAINING


async def test_send_batch_shapes_points():
    conn = _conn(measurement="plant_a")
    write_api = MagicMock()
    conn._write_api = write_api

    await conn.send_batch([_reading(21.5)])

    kwargs = write_api.write.call_args.kwargs
    assert kwargs["bucket"] == "telemetry"
    assert kwargs["org"] == "acme"
    points = kwargs["record"]
    assert len(points) == 1
    line = points[0].to_line_protocol()
    assert line.startswith("plant_a,")
    assert "device_id=d1" in line and "tag_id=temp" in line
    assert "value=21.5" in line
    health = await conn.health()
    assert health["points_written"] == 1


async def test_send_batch_skips_non_numeric_values():
    conn = _conn()
    write_api = MagicMock()
    conn._write_api = write_api

    await conn.send_batch([
        _reading("OPEN"), _reading(None), _reading(True), _reading(7),
    ])
    points = write_api.write.call_args.kwargs["record"]
    assert len(points) == 1
    assert "value=7" in points[0].to_line_protocol()

    write_api.write.reset_mock()
    await conn.send_batch([_reading("also-not-a-number")])
    write_api.write.assert_not_called()


async def test_send_batch_accepts_epoch_and_iso_timestamps():
    conn = _conn()
    write_api = MagicMock()
    conn._write_api = write_api

    await conn.send_batch([
        _reading(1.0, ts=1720000000),
        _reading(2.0, ts="2026-07-08T12:00:00Z"),
        _reading(3.0, ts="2026-07-08T12:00:00+00:00"),
    ])
    points = write_api.write.call_args.kwargs["record"]
    lines = [p.to_line_protocol() for p in points]
    assert lines[0].endswith(" 1720000000000000000")
    iso_ns = str(1783512000 * 10**9)
    assert lines[1].endswith(f" {iso_ns}")
    assert lines[2].endswith(f" {iso_ns}")


async def test_send_batch_raises_on_write_error():
    conn = _conn()
    write_api = MagicMock()
    write_api.write.side_effect = ConnectionError("influx down")
    conn._write_api = write_api
    with pytest.raises(ConnectionError, match="influx down"):
        await conn.send_batch([_reading(1.0)])
    assert (await conn.health())["points_written"] == 0

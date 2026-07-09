"""Tests for the Sparkplug B connector — hand-rolled protobuf encoder,
NBIRTH/NDATA topics and payloads, alias table, and seq cycling."""

from __future__ import annotations

import struct
from unittest.mock import AsyncMock

import pytest

from runpilot.config.schema import SparkplugConnectorConfig
from runpilot.connectors.sparkplug import (
    SparkplugConnector,
    encode_metric,
    encode_payload,
    encode_varint,
)

# ── manual protobuf decoder (test-only, verifies round-trip) ───────

def _read_varint(buf: bytes, i: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = buf[i]
        i += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, i
        shift += 7


def _decode(buf: bytes) -> dict[int, list]:
    """Parse one protobuf message into {field_number: [values]}."""
    fields: dict[int, list] = {}
    i = 0
    while i < len(buf):
        key, i = _read_varint(buf, i)
        field, wire = key >> 3, key & 0x07
        if wire == 0:  # varint
            val, i = _read_varint(buf, i)
        elif wire == 1:  # fixed64
            val = buf[i:i + 8]
            i += 8
        elif wire == 2:  # len-delimited
            length, i = _read_varint(buf, i)
            val = buf[i:i + length]
            i += length
        else:
            raise AssertionError(f"unexpected wire type {wire}")
        fields.setdefault(field, []).append(val)
    return fields


def _item(tag: str, value: float, ts: float = 1.5) -> dict:
    return {"tag_id": tag, "device_id": "d1", "value": value,
            "timestamp": ts, "quality": "good", "unit": ""}


def _conn() -> SparkplugConnector:
    cfg = SparkplugConnectorConfig(group_id="plant", node_id="edge-7")
    return SparkplugConnector("sp1", cfg)


# ── encoder ────────────────────────────────────────────────────────

@pytest.mark.parametrize("n,expected", [
    (0, b"\x00"),
    (1, b"\x01"),
    (127, b"\x7f"),
    (128, b"\x80\x01"),
    (300, b"\xac\x02"),
])
def test_encode_varint_known_vectors(n, expected):
    assert encode_varint(n) == expected


def test_encode_payload_round_trip():
    ts = 1_750_000_000_123
    metric = encode_metric(0.1, ts, alias=3, name="temp")
    payload = encode_payload([metric], seq=7, ts_ms=ts)

    fields = _decode(payload)
    assert fields[1] == [ts]  # payload timestamp
    assert fields[3] == [7]  # payload seq

    m = _decode(fields[2][0])
    assert m[1] == [b"temp"]  # name
    assert m[2] == [3]  # alias
    assert m[3] == [ts]  # metric timestamp
    assert m[4] == [10]  # datatype Double
    # fixed64 little-endian IEEE754, bit-exact
    assert m[18][0] == struct.pack("<d", 0.1)
    assert struct.unpack("<d", m[18][0])[0] == 0.1


# ── NBIRTH / NDATA ─────────────────────────────────────────────────

async def test_nbirth_topic_and_named_metrics():
    conn = _conn()
    client = AsyncMock()
    # register a tag first so the birth certificate has to include it
    await conn._publish_data(client, [_item("temp", 21.5)])
    await conn._publish_birth(client)

    topic, payload = client.publish.await_args.args
    assert topic == "spBv1.0/plant/NBIRTH/edge-7"
    assert client.publish.await_args.kwargs["qos"] == 0

    fields = _decode(payload)
    assert fields[3] == [0]  # NBIRTH seq is always 0
    metrics = [_decode(raw) for raw in fields[2]]
    bd_seq = metrics[0]
    assert bd_seq[1] == [b"bdSeq"] and bd_seq[2] == [0]
    assert struct.unpack("<d", bd_seq[18][0])[0] == 0.0  # first session
    temp = metrics[1]
    assert temp[1] == [b"temp"]  # NBIRTH metrics carry names
    assert struct.unpack("<d", temp[18][0])[0] == 21.5


async def test_ndata_alias_only_after_first_sight():
    conn = _conn()
    client = AsyncMock()

    await conn._publish_data(client, [_item("temp", 1.0)])
    topic, payload = client.publish.await_args.args
    assert topic == "spBv1.0/plant/NDATA/edge-7"
    first = _decode(_decode(payload)[2][0])
    assert first[1] == [b"temp"]  # new tag: name+alias shipped once
    assert first[2] == [1]

    await conn._publish_data(client, [_item("temp", 2.0)])
    payload = client.publish.await_args.args[1]
    fields = _decode(payload)
    metric = _decode(fields[2][0])
    assert 1 not in metric  # alias-only: no name field
    assert metric[2] == [1]
    assert struct.unpack("<d", metric[18][0])[0] == 2.0
    assert metric[3] == [1500]  # item timestamp 1.5 s -> ms
    assert fields[3] == [2]  # second NDATA seq


async def test_seq_wraps_255_to_1():
    conn = _conn()
    client = AsyncMock()
    conn._seq = 254
    await conn._publish_data(client, [_item("a", 1.0)])
    assert _decode(client.publish.await_args.args[1])[3] == [255]
    await conn._publish_data(client, [_item("a", 2.0)])
    assert _decode(client.publish.await_args.args[1])[3] == [1]


async def test_non_numeric_and_empty_batches_publish_nothing():
    conn = _conn()
    client = AsyncMock()
    await conn._publish_data(client, [_item("s", "not-a-number"), {}])
    client.publish.assert_not_awaited()


async def test_send_batch_queues_and_health_reports():
    conn = _conn()
    await conn.send_batch([_item("t", 1.0)])
    health = await conn.health()
    assert health["queue_depth"] == 1
    assert health["connector_id"] == "sp1"

"""Tests for the S3 output connector — gzipped JSONL objects."""

from __future__ import annotations

import gzip
import json
import re
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

boto3 = pytest.importorskip("boto3")

from botocore.exceptions import ClientError  # noqa: E402

from runpilot.config.schema import S3ConnectorConfig  # noqa: E402
from runpilot.connectors.s3 import S3Connector  # noqa: E402


def _reading(i: int) -> dict:
    return {"tag_id": f"t{i}", "device_id": "d1", "value": float(i),
            "timestamp": 1000.0 + i, "quality": "good", "unit": ""}


def _connector(**overrides) -> tuple[S3Connector, MagicMock]:
    cfg = S3ConnectorConfig(
        bucket="tele-bucket", prefix="plant-a/", **overrides
    )
    conn = S3Connector("s3-1", cfg)
    conn._client = MagicMock()
    return conn, conn._client


async def test_send_batch_writes_gzipped_jsonl_roundtrip():
    conn, client = _connector()
    batch = [_reading(i) for i in range(3)]
    await conn.send_batch(batch)

    client.put_object.assert_called_once()
    kwargs = client.put_object.call_args.kwargs
    assert kwargs["Bucket"] == "tele-bucket"
    assert kwargs["ContentType"] == "application/x-ndjson"
    assert kwargs["ContentEncoding"] == "gzip"

    lines = gzip.decompress(kwargs["Body"]).decode().splitlines()
    assert [json.loads(line) for line in lines] == batch


async def test_send_batch_chunks_by_max_batch_rows():
    conn, client = _connector(max_batch_rows=2)
    await conn.send_batch([_reading(i) for i in range(5)])

    assert client.put_object.call_count == 3  # 2 + 2 + 1
    sizes = [
        len(gzip.decompress(c.kwargs["Body"]).decode().splitlines())
        for c in client.put_object.call_args_list
    ]
    assert sizes == [2, 2, 1]
    keys = [c.kwargs["Key"] for c in client.put_object.call_args_list]
    assert len(set(keys)) == 3  # uuid suffix makes each key unique


async def test_object_key_layout_prefix_and_date():
    conn, client = _connector()
    await conn.send_batch([_reading(0)])

    key = client.put_object.call_args.kwargs["Key"]
    today = datetime.now(timezone.utc)
    assert key.startswith(f"plant-a/{today:%Y/%m/%d}/")
    assert re.fullmatch(
        r"plant-a/\d{4}/\d{2}/\d{2}/\d{6}-[0-9a-f]{8}\.jsonl\.gz", key
    )


async def test_put_object_error_propagates():
    conn, client = _connector()
    client.put_object.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "no"}}, "PutObject"
    )
    with pytest.raises(ClientError):
        await conn.send_batch([_reading(0)])
    health = await conn.health()
    assert health["objects_written"] == 0


async def test_health_counts_objects_written():
    conn, client = _connector(max_batch_rows=2)
    await conn.send_batch([_reading(i) for i in range(5)])
    health = await conn.health()
    assert health["objects_written"] == 3
    assert health["connector_id"] == "s3-1"

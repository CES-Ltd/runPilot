"""AWS S3 output connector — gzipped JSONL objects via boto3.

Batches are chunked into ``max_batch_rows`` rows; each chunk is written
as one gzip-compressed JSONL object under a UTC date-partitioned key:

    {prefix}YYYY/MM/DD/HHMMSS-<uuid8>.jsonl.gz

Credentials come from the standard boto3 chain (env vars, profile,
instance role). ``endpoint_url`` points the client at MinIO, Cloudflare
R2, or any other S3-compatible store. A failed ``put_object`` raises so
ConnectorManager retries and buffers the batch — errors are never
swallowed.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import uuid
from datetime import datetime, timezone
from typing import Any

import boto3
import structlog
from botocore.exceptions import BotoCoreError, ClientError

from runpilot.config.schema import S3ConnectorConfig
from runpilot.connectors.base import ConnectorState, OutputConnector

_log = structlog.get_logger()


class S3Connector(OutputConnector):
    """Writes telemetry batches to S3 as gzipped JSONL objects."""

    def __init__(self, connector_id: str, config: S3ConnectorConfig) -> None:
        super().__init__(connector_id)
        self._cfg = config
        self._client: Any = None
        self._objects_written = 0

    async def start(self) -> None:
        kwargs: dict[str, Any] = {"region_name": self._cfg.region}
        if self._cfg.endpoint_url:
            kwargs["endpoint_url"] = self._cfg.endpoint_url
        self._client = await asyncio.to_thread(
            boto3.client, "s3", **kwargs
        )
        self._state = ConnectorState.RUNNING
        _log.info(
            "s3 connector started",
            connector_id=self.connector_id,
            bucket=self._cfg.bucket,
            endpoint_url=self._cfg.endpoint_url,
        )

    async def stop(self) -> None:
        self._client = None
        self._state = ConnectorState.DRAINING

    def _object_key(self, now: datetime) -> str:
        return (
            f"{self._cfg.prefix}{now:%Y/%m/%d}/"
            f"{now:%H%M%S}-{uuid.uuid4().hex[:8]}.jsonl.gz"
        )

    @staticmethod
    def _gzip_jsonl(chunk: list[dict[str, Any]]) -> bytes:
        lines = "".join(json.dumps(item) + "\n" for item in chunk)
        return gzip.compress(lines.encode())

    async def _put_object(self, key: str, body: bytes) -> None:
        await asyncio.to_thread(
            self._client.put_object,
            Bucket=self._cfg.bucket,
            Key=key,
            Body=body,
            ContentType="application/x-ndjson",
            ContentEncoding="gzip",
        )

    async def send_batch(self, batch: list[dict[str, Any]]) -> None:
        assert self._client is not None
        rows = self._cfg.max_batch_rows
        for start in range(0, len(batch), rows):
            chunk = batch[start : start + rows]
            key = self._object_key(datetime.now(timezone.utc))
            try:
                await self._put_object(key, self._gzip_jsonl(chunk))
            except (ClientError, BotoCoreError):
                _log.warning(
                    "s3 put_object failed",
                    connector_id=self.connector_id,
                    bucket=self._cfg.bucket,
                    key=key,
                    rows=len(chunk),
                )
                raise
            self._objects_written += 1
            _log.debug(
                "s3 object written",
                connector_id=self.connector_id,
                key=key,
                rows=len(chunk),
            )

    async def health(self) -> dict[str, Any]:
        return {
            "connector_id": self.connector_id,
            "state": self._state.value,
            "objects_written": self._objects_written,
        }

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return S3ConnectorConfig.model_json_schema()

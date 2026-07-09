"""InfluxDB 2.x output connector — line-protocol points via the sync
client in a worker thread.

The API token is read from an environment variable (named in config as
``token_env``) so tokens never appear in YAML. Non-numeric readings are
skipped: InfluxDB fields are typed and the "value" field is a float.
Write errors propagate so ConnectorManager retries the batch.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from typing import Any

import structlog
from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS

from runpilot.config.schema import InfluxDBConnectorConfig
from runpilot.connectors.base import ConnectorState, OutputConnector

_log = structlog.get_logger()


def _parse_time(raw: Any) -> datetime | None:
    """Accept epoch seconds (int/float) or an ISO-8601 string."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(raw, tz=timezone.utc)
    if isinstance(raw, str):
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


class InfluxDBConnector(OutputConnector):
    def __init__(
        self, connector_id: str, config: InfluxDBConnectorConfig
    ) -> None:
        super().__init__(connector_id)
        self._cfg = config
        self._client: InfluxDBClient | None = None
        self._write_api: Any = None
        self._points_written = 0

    async def start(self) -> None:
        token = os.environ.get(self._cfg.token_env)
        if not token:
            raise RuntimeError(
                f"InfluxDB connector {self.connector_id!r}: environment "
                f"variable {self._cfg.token_env!r} is not set (it must "
                "hold the API token)"
            )
        self._client = await asyncio.to_thread(
            InfluxDBClient,
            url=self._cfg.url,
            token=token,
            org=self._cfg.org,
        )
        self._write_api = self._client.write_api(write_options=SYNCHRONOUS)
        self._state = ConnectorState.RUNNING
        _log.info(
            "influxdb_started",
            connector_id=self.connector_id,
            url=self._cfg.url,
            bucket=self._cfg.bucket,
        )

    async def stop(self) -> None:
        if self._client:
            await asyncio.to_thread(self._client.close)
            self._client = None
            self._write_api = None
        self._state = ConnectorState.DRAINING

    def _point(self, item: dict[str, Any]) -> Point | None:
        value = item.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        point = Point(self._cfg.measurement).field("value", float(value))
        for tag_key in ("tag_id", "device_id"):
            if item.get(tag_key) is not None:
                point.tag(tag_key, str(item[tag_key]))
        ts = _parse_time(item.get("timestamp"))
        if ts is not None:
            point.time(ts)
        return point

    async def send_batch(self, batch: list[dict[str, Any]]) -> None:
        assert self._write_api is not None
        points = [
            p for p in (self._point(i) for i in batch) if p is not None
        ]
        if not points:
            return
        await asyncio.to_thread(
            self._write_api.write,
            bucket=self._cfg.bucket,
            org=self._cfg.org,
            record=points,
        )
        self._points_written += len(points)

    async def health(self) -> dict[str, Any]:
        return {
            "connector_id": self.connector_id,
            "state": self._state.value,
            "points_written": self._points_written,
        }

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return InfluxDBConnectorConfig.model_json_schema()

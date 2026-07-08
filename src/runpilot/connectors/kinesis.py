"""AWS Kinesis output connector — boto3 put_records in a worker thread.

Credentials come from the standard boto3 chain (env vars, profile,
instance role). A non-zero FailedRecordCount raises so ConnectorManager
retries the batch.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import boto3

from runpilot.config.schema import KinesisConnectorConfig
from runpilot.connectors.base import ConnectorState, OutputConnector

_MAX_RECORDS = 500  # Kinesis put_records API limit


class KinesisConnector(OutputConnector):
    def __init__(
        self, connector_id: str, config: KinesisConnectorConfig
    ) -> None:
        super().__init__(connector_id)
        self._cfg = config
        self._client: Any = None

    async def start(self) -> None:
        self._client = await asyncio.to_thread(
            boto3.client, "kinesis", region_name=self._cfg.region
        )
        self._state = ConnectorState.RUNNING

    async def stop(self) -> None:
        self._client = None
        self._state = ConnectorState.DRAINING

    def _record(self, item: dict[str, Any]) -> dict[str, Any]:
        key = str(item.get(self._cfg.partition_key_field) or "runpilot")
        return {
            "Data": (json.dumps(item) + "\n").encode(),
            "PartitionKey": key[:256],
        }

    async def send_batch(self, batch: list[dict[str, Any]]) -> None:
        assert self._client is not None
        records = [self._record(i) for i in batch]
        for start in range(0, len(records), _MAX_RECORDS):
            chunk = records[start : start + _MAX_RECORDS]
            resp = await asyncio.to_thread(
                self._client.put_records,
                Records=chunk,
                StreamName=self._cfg.stream_name,
            )
            failed = resp.get("FailedRecordCount", 0)
            if failed:
                raise IOError(f"Kinesis rejected {failed}/{len(chunk)} records")

    async def health(self) -> dict[str, Any]:
        return {"connector_id": self.connector_id, "state": self._state.value}

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return KinesisConnectorConfig.model_json_schema()

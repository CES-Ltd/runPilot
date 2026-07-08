"""HTTP webhook output connector — POSTs batches with exponential-backoff retry."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from runpilot.config.schema import HTTPConnectorConfig
from runpilot.connectors.base import ConnectorState, OutputConnector

_MAX_ATTEMPTS = 5
_MAX_BACKOFF_S = 300.0


class HTTPConnector(OutputConnector):
    def __init__(self, connector_id: str, config: HTTPConnectorConfig) -> None:
        super().__init__(connector_id)
        self._cfg = config
        self._client: httpx.AsyncClient | None = None

    async def start(self) -> None:
        self._client = httpx.AsyncClient(
            headers=self._cfg.headers,
            timeout=self._cfg.timeout_s,
        )
        self._state = ConnectorState.RUNNING

    async def stop(self) -> None:
        if self._client:
            await self._client.aclose()
        self._state = ConnectorState.DRAINING

    async def send_batch(self, batch: list[dict[str, Any]]) -> None:
        for i in range(0, max(len(batch), 1), self._cfg.batch_size):
            await self._post_with_retry(batch[i : i + self._cfg.batch_size])

    async def _post_with_retry(self, chunk: list[dict[str, Any]]) -> None:
        assert self._client is not None
        backoff = 1.0
        for attempt in range(_MAX_ATTEMPTS):
            try:
                resp = await self._client.request(
                    self._cfg.method,
                    self._cfg.url,
                    content=json.dumps(chunk).encode(),
                    headers={"Content-Type": "application/json"},
                )
                resp.raise_for_status()
                return
            except Exception:
                if attempt == _MAX_ATTEMPTS - 1:
                    raise
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _MAX_BACKOFF_S)

    async def health(self) -> dict[str, Any]:
        return {"connector_id": self.connector_id, "state": self._state.value}

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return HTTPConnectorConfig.model_json_schema()

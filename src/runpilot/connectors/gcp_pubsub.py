"""Google Cloud Pub/Sub output connector — sync PublisherClient in threads.

Credentials come from Application Default Credentials
(GOOGLE_APPLICATION_CREDENTIALS or workload identity). publish() is
non-blocking, but resolving the returned futures blocks — that happens
in a worker thread. Any failed publish raises so ConnectorManager
retries and buffers the batch.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import structlog
from google.cloud.pubsub_v1 import PublisherClient
from google.cloud.pubsub_v1.types import PublisherOptions

from runpilot.config.schema import GCPPubSubConnectorConfig
from runpilot.connectors.base import ConnectorState, OutputConnector

_log = structlog.get_logger()

_RESULT_TIMEOUT_S = 30


class GCPPubSubConnector(OutputConnector):
    def __init__(
        self, connector_id: str, config: GCPPubSubConnectorConfig
    ) -> None:
        super().__init__(connector_id)
        self._cfg = config
        self._client: Any = None
        self._topic_path: str = ""

    def _make_client(self) -> Any:
        if self._cfg.ordering_key_field:
            return PublisherClient(
                publisher_options=PublisherOptions(
                    enable_message_ordering=True
                )
            )
        return PublisherClient()

    async def start(self) -> None:
        self._client = await asyncio.to_thread(self._make_client)
        self._topic_path = self._client.topic_path(
            self._cfg.project, self._cfg.topic
        )
        self._state = ConnectorState.RUNNING
        _log.info(
            "pubsub_connector_started",
            connector_id=self.connector_id,
            topic=self._topic_path,
        )

    async def stop(self) -> None:
        if self._client is not None:
            client, self._client = self._client, None
            try:  # best-effort — flushes pending publishes
                await asyncio.to_thread(client.stop)
            except Exception as exc:
                _log.warning(
                    "pubsub_stop_failed",
                    connector_id=self.connector_id,
                    error=str(exc),
                )
        self._state = ConnectorState.DRAINING

    def _publish(self, item: dict[str, Any]) -> Any:
        data = json.dumps(item).encode()
        field = self._cfg.ordering_key_field
        if field:
            return self._client.publish(
                self._topic_path,
                data,
                ordering_key=str(item.get(field, "")),
            )
        return self._client.publish(self._topic_path, data)

    async def send_batch(self, batch: list[dict[str, Any]]) -> None:
        assert self._client is not None
        futures = [self._publish(item) for item in batch]
        # future.result() blocks — resolve off the event loop. Raises on
        # any failed publish so ConnectorManager retries the batch.
        await asyncio.to_thread(
            lambda: [f.result(timeout=_RESULT_TIMEOUT_S) for f in futures]
        )

    async def health(self) -> dict[str, Any]:
        return {
            "connector_id": self.connector_id,
            "state": self._state.value,
            "topic": self._topic_path,
        }

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return GCPPubSubConnectorConfig.model_json_schema()

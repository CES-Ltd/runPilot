"""Azure Event Hubs output connector — azure-eventhub async producer."""

from __future__ import annotations

import json
from typing import Any

from azure.eventhub import EventData
from azure.eventhub.aio import EventHubProducerClient

from runpilot.config.schema import EventHubConnectorConfig
from runpilot.connectors.base import ConnectorState, OutputConnector


class EventHubConnector(OutputConnector):
    def __init__(
        self, connector_id: str, config: EventHubConnectorConfig
    ) -> None:
        super().__init__(connector_id)
        self._cfg = config
        self._client: EventHubProducerClient | None = None

    async def start(self) -> None:
        self._client = EventHubProducerClient.from_connection_string(
            self._cfg.connection_string.get_secret_value(),
            eventhub_name=self._cfg.event_hub,
        )
        self._state = ConnectorState.RUNNING

    async def stop(self) -> None:
        if self._client:
            await self._client.close()
            self._client = None
        self._state = ConnectorState.DRAINING

    async def send_batch(self, batch: list[dict[str, Any]]) -> None:
        assert self._client is not None
        eh_batch = await self._client.create_batch()
        for item in batch:
            event = EventData(json.dumps(item))
            try:
                eh_batch.add(event)
            except ValueError:  # batch full — flush and continue
                await self._client.send_batch(eh_batch)
                eh_batch = await self._client.create_batch()
                eh_batch.add(event)
        if len(eh_batch) > 0:
            await self._client.send_batch(eh_batch)

    async def health(self) -> dict[str, Any]:
        return {"connector_id": self.connector_id, "state": self._state.value}

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return EventHubConnectorConfig.model_json_schema()

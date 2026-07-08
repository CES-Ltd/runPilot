"""MQTT output connector — publishes batches to an MQTT broker via aiomqtt."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import aiomqtt

from runpilot.config.schema import MQTTConnectorConfig
from runpilot.connectors.base import ConnectorState, OutputConnector


class MQTTConnector(OutputConnector):
    """
    Wraps aiomqtt in a long-running task with an internal queue so
    send_batch() returns immediately (non-blocking for the caller).
    """

    def __init__(self, connector_id: str, config: MQTTConnectorConfig) -> None:
        super().__init__(connector_id)
        self._cfg = config
        self._queue: asyncio.Queue[list[dict[str, Any]]] = asyncio.Queue(maxsize=1000)
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._state = ConnectorState.RUNNING
        self._task = asyncio.create_task(self._run(), name=f"mqtt-{self.connector_id}")

    async def _run(self) -> None:
        kwargs: dict[str, Any] = {
            "hostname": self._cfg.broker,
            "port": self._cfg.port,
        }
        if self._cfg.username:
            kwargs["username"] = self._cfg.username
        if self._cfg.password:
            kwargs["password"] = self._cfg.password
        if self._cfg.tls:
            import ssl
            kwargs["tls_context"] = ssl.create_default_context()

        try:
            async with aiomqtt.Client(**kwargs) as client:
                while True:
                    batch = await self._queue.get()
                    for item in batch:
                        try:
                            topic = self._cfg.topic_template.format_map(item)
                        except KeyError:
                            topic = self._cfg.topic_template
                        await client.publish(
                            topic,
                            json.dumps(item).encode(),
                            qos=self._cfg.qos,
                        )
        except asyncio.CancelledError:
            pass
        except Exception:
            self._state = ConnectorState.DEGRADED

    async def send_batch(self, batch: list[dict[str, Any]]) -> None:
        await self._queue.put(batch)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._state = ConnectorState.DRAINING

    async def health(self) -> dict[str, Any]:
        return {
            "connector_id": self.connector_id,
            "state": self._state.value,
            "queue_depth": self._queue.qsize(),
        }

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return MQTTConnectorConfig.model_json_schema()

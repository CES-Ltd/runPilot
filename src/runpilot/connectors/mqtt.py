"""MQTT output connector — publishes batches to an MQTT broker via aiomqtt."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import aiomqtt
import structlog

from runpilot.config.schema import MQTTConnectorConfig
from runpilot.connectors.base import ConnectorState, OutputConnector

_log = structlog.get_logger()
_TOPIC_UNSAFE = re.compile(r"[#+\x00]")
_BACKOFF_INIT = 1.0
_BACKOFF_MAX = 60.0


def _sanitize_topic(topic: str) -> str:
    return _TOPIC_UNSAFE.sub("_", topic)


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

    def _build_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "hostname": self._cfg.broker,
            "port": self._cfg.port,
        }
        if self._cfg.username:
            kwargs["username"] = self._cfg.username
        if self._cfg.password:
            kwargs["password"] = self._cfg.password.get_secret_value()
        if self._cfg.tls:
            import ssl
            kwargs["tls_context"] = ssl.create_default_context()
        return kwargs

    async def _run(self) -> None:
        kwargs = self._build_kwargs()
        backoff = _BACKOFF_INIT

        while True:
            try:
                async with aiomqtt.Client(**kwargs) as client:
                    self._state = ConnectorState.RUNNING
                    backoff = _BACKOFF_INIT
                    _log.info("mqtt_connected", connector_id=self.connector_id)
                    while True:
                        batch = await self._queue.get()
                        for item in batch:
                            try:
                                topic = _sanitize_topic(
                                    self._cfg.topic_template.format_map(item)
                                )
                            except KeyError:
                                topic = _sanitize_topic(self._cfg.topic_template)
                            await client.publish(
                                topic,
                                json.dumps(item).encode(),
                                qos=self._cfg.qos,
                            )
            except asyncio.CancelledError:
                return
            except Exception:
                self._state = ConnectorState.DEGRADED
                _log.exception(
                    "mqtt_connection_lost",
                    connector_id=self.connector_id,
                    backoff=backoff,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _BACKOFF_MAX)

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

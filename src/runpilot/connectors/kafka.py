"""Kafka output connector — aiokafka producer.

Also reaches Azure Event Hubs' Kafka endpoint, Confluent, MSK, and Redpanda
via SASL_SSL + PLAIN.
"""

from __future__ import annotations

import json
from typing import Any

from aiokafka import AIOKafkaProducer

from runpilot.config.schema import KafkaConnectorConfig
from runpilot.connectors.base import ConnectorState, OutputConnector


class KafkaConnector(OutputConnector):
    def __init__(self, connector_id: str, config: KafkaConnectorConfig) -> None:
        super().__init__(connector_id)
        self._cfg = config
        self._producer: AIOKafkaProducer | None = None

    def _kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "bootstrap_servers": self._cfg.bootstrap_servers,
            "security_protocol": self._cfg.security_protocol,
        }
        if self._cfg.sasl_mechanism:
            kwargs["sasl_mechanism"] = self._cfg.sasl_mechanism
            kwargs["sasl_plain_username"] = self._cfg.sasl_username
            kwargs["sasl_plain_password"] = (
                self._cfg.sasl_password.get_secret_value()
                if self._cfg.sasl_password
                else None
            )
        return kwargs

    async def start(self) -> None:
        self._producer = AIOKafkaProducer(**self._kwargs())
        await self._producer.start()
        self._state = ConnectorState.RUNNING

    async def stop(self) -> None:
        if self._producer:
            await self._producer.stop()
            self._producer = None
        self._state = ConnectorState.DRAINING

    async def send_batch(self, batch: list[dict[str, Any]]) -> None:
        assert self._producer is not None
        for item in batch:
            key = str(item.get("tag_id", "")).encode() or None
            await self._producer.send(
                self._cfg.topic, json.dumps(item).encode(), key=key
            )
        await self._producer.flush()

    async def health(self) -> dict[str, Any]:
        return {"connector_id": self.connector_id, "state": self._state.value}

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return KafkaConnectorConfig.model_json_schema()

"""Output connector interface — MQTT, HTTP, Kafka, etc."""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import Enum
from typing import Any


class ConnectorState(str, Enum):
    INIT = "init"
    RUNNING = "running"
    DEGRADED = "degraded"
    SUSPENDED = "suspended"
    DRAINING = "draining"


class OutputConnector(ABC):
    """Base class for all output connectors."""

    def __init__(self, connector_id: str) -> None:
        self.connector_id = connector_id
        self._state = ConnectorState.INIT

    @property
    def state(self) -> ConnectorState:
        return self._state

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def send_batch(self, batch: list[dict[str, Any]]) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def health(self) -> dict[str, Any]: ...

    @classmethod
    @abstractmethod
    def config_schema(cls) -> dict[str, Any]: ...

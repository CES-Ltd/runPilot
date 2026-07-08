"""PLC driver interface — all drivers implement this Protocol."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Protocol, runtime_checkable


class Quality(str, Enum):
    GOOD = "good"
    UNCERTAIN = "uncertain"
    BAD = "bad"


@dataclass(frozen=True, slots=True)
class TagReading:
    """Normalized reading from any PLC driver."""
    timestamp_utc: datetime
    tag_id: str
    value: Any
    raw_value: Any
    quality: Quality
    unit: str
    data_type: str
    device_id: str
    sequence: int

    @classmethod
    def now(cls, **kwargs: Any) -> TagReading:
        return cls(timestamp_utc=datetime.now(timezone.utc), **kwargs)


@dataclass
class DriverCapabilities:
    supports_subscription: bool = False
    supports_write: bool = False
    supports_browse: bool = False
    max_concurrent_reads: int = 1
    protocols: list[str] = field(default_factory=list)


class ConnectionState(str, Enum):
    INIT = "init"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    BACKOFF = "backoff"


@runtime_checkable
class PLCDriver(Protocol):
    """Interface every PLC driver must satisfy."""

    @property
    def device_id(self) -> str: ...

    @property
    def state(self) -> ConnectionState: ...

    async def connect(self) -> None: ...

    async def disconnect(self) -> None: ...

    async def read_tags(self, tag_ids: list[str]) -> list[TagReading]: ...

    async def write_tag(self, tag_id: str, value: Any) -> None: ...

    async def subscribe(self, tag_ids: list[str], callback: Any) -> None: ...

    async def health_check(self) -> bool: ...

    def get_capabilities(self) -> DriverCapabilities: ...

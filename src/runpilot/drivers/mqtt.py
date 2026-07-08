"""MQTT ingest driver — subscribes to topics, serves read_tags from a cache.

Address format: "<topic>" for scalar payloads (42.5, true) or
"<topic>:$.<dot.path>" for JSON payloads, e.g. "factory/line1:$.data.temp".
Exact-match topics only; values must be numeric/bool to survive the NATS
pipeline's float coercion.
# ponytail: wildcard topics + Sparkplug B are out of scope — add when a
# gateway that needs them shows up.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from datetime import datetime, timezone
from typing import Any

import aiomqtt
import structlog

from runpilot.config.schema import DeviceConfig, TagConfig
from runpilot.drivers.base import (
    ConnectionState,
    DriverCapabilities,
    Quality,
    TagReading,
)

_log = structlog.get_logger()
_seq = itertools.count(1)
_STALE_FACTOR = 5
_CONNECT_TIMEOUT_S = 10.0


def _parse_address(address: str) -> tuple[str, list[str]]:
    """Split "topic" or "topic:$.a.b" → (topic, path)."""
    if ":$." in address:
        topic, path = address.rsplit(":$.", 1)
        return topic, path.split(".")
    return address, []


def _extract(payload: bytes, path: list[str]) -> Any:
    if not path:
        text = payload.decode().strip()
        if text.lower() in ("true", "false"):
            return text.lower() == "true"
        return float(text)
    obj: Any = json.loads(payload)
    for key in path:
        obj = obj[int(key)] if isinstance(obj, list) else obj[key]
    return obj


class MqttDriver:
    """Push-based driver. One connection attempt per connect(); when the
    connection dies the state flips to DISCONNECTED and DriverManager's
    health loop owns the reconnect/backoff — drivers stay dumb."""

    def __init__(self, config: DeviceConfig) -> None:
        self._config = config
        self._state = ConnectionState.INIT
        self._tags: dict[str, TagConfig] = {
            t.name: t for g in config.poll_groups for t in g.tags
        }
        # topic -> [(tag_id, tag, json_path)]
        self._topic_map: dict[str, list[tuple[str, TagConfig, list[str]]]] = {}
        for tid, tag in self._tags.items():
            topic, path = _parse_address(tag.address)
            self._topic_map.setdefault(topic, []).append((tid, tag, path))
        # tag_id -> (raw, quality, received_at)
        self._cache: dict[str, tuple[Any, Quality, datetime]] = {}
        self._client: aiomqtt.Client | None = None
        self._task: asyncio.Task[None] | None = None
        self._connected_evt = asyncio.Event()

    @property
    def device_id(self) -> str:
        return self._config.id

    @property
    def state(self) -> ConnectionState:
        return self._state

    def _client_kwargs(self) -> dict[str, Any]:
        extra = self._config.extra
        kwargs: dict[str, Any] = {
            "hostname": self._config.host,
            "port": self._config.port,
        }
        if extra.get("username"):
            kwargs["username"] = extra["username"]
        if extra.get("password"):
            kwargs["password"] = extra["password"]
        if extra.get("tls"):
            import ssl

            kwargs["tls_context"] = ssl.create_default_context()
        return kwargs

    async def connect(self) -> None:
        self._state = ConnectionState.CONNECTING
        self._connected_evt = asyncio.Event()
        self._task = asyncio.create_task(
            self._run(), name=f"mqtt-drv-{self.device_id}"
        )
        try:
            await asyncio.wait_for(
                self._connected_evt.wait(), timeout=_CONNECT_TIMEOUT_S
            )
        except asyncio.TimeoutError:
            await self.disconnect()
            raise ConnectionError(
                f"MQTT connect failed: {self._config.host}:{self._config.port}"
            ) from None

    async def _run(self) -> None:
        try:
            async with aiomqtt.Client(**self._client_kwargs()) as client:
                self._client = client
                qos = int(self._config.extra.get("qos", 0))
                for topic in self._topic_map:
                    await client.subscribe(topic, qos=qos)
                self._state = ConnectionState.CONNECTED
                self._connected_evt.set()
                async for msg in client.messages:
                    self._on_message(str(msg.topic), bytes(msg.payload or b""))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _log.warning(
                "mqtt_driver_connection_lost",
                device_id=self.device_id,
                error=str(exc),
            )
        finally:
            self._client = None
            self._state = ConnectionState.DISCONNECTED

    def _on_message(self, topic: str, payload: bytes) -> None:
        now = datetime.now(timezone.utc)
        for tag_id, _tag, path in self._topic_map.get(topic, []):
            try:
                self._cache[tag_id] = (_extract(payload, path), Quality.GOOD, now)
            except Exception:
                # visible failure beats a silent stale value
                self._cache[tag_id] = (None, Quality.BAD, now)

    async def disconnect(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        self._client = None
        self._state = ConnectionState.DISCONNECTED

    async def read_tags(self, tag_ids: list[str]) -> list[TagReading]:
        now = datetime.now(timezone.utc)
        out: list[TagReading] = []
        for tid in tag_ids:
            tag = self._tags.get(tid)
            cached = self._cache.get(tid)
            if tag is None or cached is None:
                out.append(self._bad(tid))
                continue
            raw, quality, received = cached
            if quality == Quality.GOOD:
                stale_s = tag.poll_interval_ms / 1000.0 * _STALE_FACTOR
                if (now - received).total_seconds() > stale_s:
                    quality = Quality.UNCERTAIN
            value = (
                raw * tag.scale_factor + tag.scale_offset
                if isinstance(raw, (int, float)) and not isinstance(raw, bool)
                else raw
            )
            out.append(TagReading.now(
                tag_id=tid,
                value=value,
                raw_value=raw,
                quality=quality,
                unit=tag.unit,
                data_type=tag.data_type,
                device_id=self.device_id,
                sequence=next(_seq),
            ))
        return out

    def _bad(self, tag_id: str) -> TagReading:
        tag = self._tags.get(tag_id)
        return TagReading.now(
            tag_id=tag_id,
            value=None,
            raw_value=None,
            quality=Quality.BAD,
            unit=tag.unit if tag else "",
            data_type=tag.data_type if tag else "unknown",
            device_id=self.device_id,
            sequence=next(_seq),
        )

    async def write_tag(self, tag_id: str, value: Any) -> None:
        if not self._config.extra.get("write_enabled"):
            raise PermissionError("Write not enabled for this device")
        tag = self._tags.get(tag_id)
        if not tag or not tag.writable:
            raise ValueError(f"Tag {tag_id!r} not writable")
        if not self._client:
            raise ConnectionError("Not connected")
        topic, _ = _parse_address(tag.address)
        topic += self._config.extra.get("write_topic_suffix", "")
        await self._client.publish(topic, json.dumps(value).encode())

    async def subscribe(self, tag_ids: list[str], callback: Any) -> None:
        raise NotImplementedError("MQTT driver caches internally; poll read_tags")

    async def health_check(self) -> bool:
        return self._state == ConnectionState.CONNECTED

    def get_capabilities(self) -> DriverCapabilities:
        return DriverCapabilities(
            supports_subscription=True,
            supports_write=True,
            supports_browse=False,
            max_concurrent_reads=16,
            protocols=["mqtt"],
        )

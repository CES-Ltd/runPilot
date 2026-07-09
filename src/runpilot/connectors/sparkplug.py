"""Sparkplug B output connector — NBIRTH/NDATA over MQTT via aiomqtt.

The Sparkplug B payload is protobuf, but RunPilot only emits double
metrics with aliases, so the encoder below is hand-rolled (~70 lines)
instead of pulling in a protobuf dependency.
"""

from __future__ import annotations

import asyncio
import struct
import time
from typing import Any

import aiomqtt
import structlog

from runpilot.config.schema import SparkplugConnectorConfig
from runpilot.connectors.base import ConnectorState, OutputConnector

_log = structlog.get_logger()
_BACKOFF_INIT = 1.0
_BACKOFF_MAX = 60.0
DATATYPE_DOUBLE = 10  # Sparkplug B datatype code
BDSEQ_ALIAS = 0  # alias reserved for the "bdSeq" metric


# ── minimal protobuf encoder (Payload/Metric subset) ──────────────


def encode_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _key(field: int, wire: int) -> bytes:
    return encode_varint((field << 3) | wire)


def encode_metric(
    value: float,
    ts_ms: int,
    alias: int,
    name: str | None = None,
) -> bytes:
    """Metric: name=1, alias=2, timestamp=3, datatype=4, double_value=18."""
    out = bytearray()
    if name is not None:
        raw = name.encode()
        out += _key(1, 2) + encode_varint(len(raw)) + raw
    out += _key(2, 0) + encode_varint(alias)
    out += _key(3, 0) + encode_varint(ts_ms)
    out += _key(4, 0) + encode_varint(DATATYPE_DOUBLE)
    out += _key(18, 1) + struct.pack("<d", value)
    return bytes(out)


def encode_payload(metrics: list[bytes], seq: int, ts_ms: int) -> bytes:
    """Payload: timestamp=1, metrics=2 (repeated embedded), seq=3."""
    out = bytearray()
    out += _key(1, 0) + encode_varint(ts_ms)
    for metric in metrics:
        out += _key(2, 2) + encode_varint(len(metric)) + metric
    out += _key(3, 0) + encode_varint(seq)
    return bytes(out)


# ── connector ─────────────────────────────────────────────────────


class SparkplugConnector(OutputConnector):
    """
    Long-running aiomqtt task fed by an internal queue (same shape as
    MQTTConnector). Publishes NBIRTH on each (re)connect, then NDATA
    batches with alias-only metrics at qos 0.
    """

    def __init__(
        self, connector_id: str, config: SparkplugConnectorConfig
    ) -> None:
        super().__init__(connector_id)
        self._cfg = config
        self._queue: asyncio.Queue[list[dict[str, Any]]] = asyncio.Queue(
            maxsize=1000
        )
        self._task: asyncio.Task[None] | None = None
        self._aliases: dict[str, int] = {}  # tag -> alias (1-based)
        self._last: dict[str, float] = {}  # last value per tag, for NBIRTH
        self._bd_seq = -1  # incremented to 0 on first session
        self._seq = 0  # NDATA seq, cycles 1..255 (0 = NBIRTH)

    async def start(self) -> None:
        self._state = ConnectorState.RUNNING
        self._task = asyncio.create_task(
            self._run(), name=f"sparkplug-{self.connector_id}"
        )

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
                    await self._publish_birth(client)
                    _log.info(
                        "sparkplug_connected",
                        connector_id=self.connector_id,
                        bd_seq=self._bd_seq,
                    )
                    while True:
                        batch = await self._queue.get()
                        await self._publish_data(client, batch)
            except asyncio.CancelledError:
                return
            except Exception:
                self._state = ConnectorState.DEGRADED
                _log.exception(
                    "sparkplug_connection_lost",
                    connector_id=self.connector_id,
                    backoff=backoff,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _BACKOFF_MAX)

    def _next_seq(self) -> int:
        self._seq = self._seq % 255 + 1  # wraps 255 -> 1
        return self._seq

    async def _publish_birth(self, client: Any) -> None:
        self._bd_seq += 1  # new session
        self._seq = 0
        ts = int(time.time() * 1000)
        metrics = [
            encode_metric(float(self._bd_seq), ts, BDSEQ_ALIAS, name="bdSeq")
        ]
        for tag, alias in self._aliases.items():
            metrics.append(
                encode_metric(self._last.get(tag, 0.0), ts, alias, name=tag)
            )
        topic = f"spBv1.0/{self._cfg.group_id}/NBIRTH/{self._cfg.node_id}"
        await client.publish(topic, encode_payload(metrics, 0, ts), qos=0)

    async def _publish_data(
        self, client: Any, batch: list[dict[str, Any]]
    ) -> None:
        now_ms = int(time.time() * 1000)
        metrics: list[bytes] = []
        for item in batch:
            tag = str(item.get("tag_name") or item.get("tag_id") or "")
            if not tag:
                continue
            try:
                value = float(item["value"])
            except (KeyError, TypeError, ValueError):
                continue  # encoder is double-only; skip non-numeric
            ts = item.get("timestamp")
            ts_ms = int(ts * 1000) if isinstance(ts, (int, float)) else now_ms
            is_new = tag not in self._aliases
            if is_new:
                # Simplification vs the full spec: a new tag mid-session
                # should trigger a re-birth (fresh NBIRTH). We instead
                # ship name+alias once inside this NDATA and go
                # alias-only afterwards.
                self._aliases[tag] = len(self._aliases) + 1
            self._last[tag] = value
            metrics.append(
                encode_metric(
                    value,
                    ts_ms,
                    self._aliases[tag],
                    name=tag if is_new else None,
                )
            )
        if not metrics:
            return
        topic = f"spBv1.0/{self._cfg.group_id}/NDATA/{self._cfg.node_id}"
        await client.publish(
            topic, encode_payload(metrics, self._next_seq(), now_ms), qos=0
        )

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
            "known_tags": len(self._aliases),
            "bd_seq": self._bd_seq,
        }

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return SparkplugConnectorConfig.model_json_schema()

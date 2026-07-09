"""Azure IoT Hub output connector — device-to-cloud MQTT via aiomqtt.

Authenticates as a single IoT Hub device using a SAS token derived from
the device's shared access key (stdlib HMAC only — no azure SDK needed).
Tokens expire, so the long-running task rebuilds the MQTT client with a
fresh token once the current one is past 90% of its TTL.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import ssl
import time
import urllib.parse
from typing import Any

import aiomqtt
import structlog

from runpilot.config.schema import AzureIoTHubConnectorConfig
from runpilot.connectors.base import ConnectorState, OutputConnector

_log = structlog.get_logger()
_BACKOFF_INIT = 1.0
_BACKOFF_MAX = 60.0
_POLL_INTERVAL_S = 1.0  # queue-wait slice between token-staleness checks
_API_VERSION = "2021-04-12"

# Injection point for tests (deterministic clocks).
_now = time.time


def generate_sas_token(
    hostname: str,
    device_id: str,
    key_b64: str,
    ttl_s: int,
    now: float | None = None,
) -> str:
    """Build an IoT Hub device SAS token using only the stdlib."""
    if now is None:
        now = _now()
    resource = urllib.parse.quote_plus(f"{hostname}/devices/{device_id}")
    expiry = int(now) + ttl_s
    digest = hmac.new(
        base64.b64decode(key_b64),
        f"{resource}\n{expiry}".encode(),
        hashlib.sha256,
    ).digest()
    sig = urllib.parse.quote_plus(base64.b64encode(digest).decode())
    return f"SharedAccessSignature sr={resource}&sig={sig}&se={expiry}"


class AzureIoTHubConnector(OutputConnector):
    """
    Wraps aiomqtt in a long-running task with an internal queue so
    send_batch() returns immediately (non-blocking for the caller).
    """

    def __init__(
        self, connector_id: str, config: AzureIoTHubConnectorConfig
    ) -> None:
        super().__init__(connector_id)
        self._cfg = config
        self._queue: asyncio.Queue[list[dict[str, Any]]] = asyncio.Queue(
            maxsize=1000
        )
        self._task: asyncio.Task[None] | None = None
        self._token_issued_at = 0.0

    @property
    def _topic(self) -> str:
        return f"devices/{self._cfg.device_id}/messages/events/"

    def _client_kwargs(self, sas_token: str) -> dict[str, Any]:
        cfg = self._cfg
        username = (
            f"{cfg.hostname}/{cfg.device_id}/?api-version={_API_VERSION}"
        )
        return {
            "hostname": cfg.hostname,
            "port": 8883,
            "identifier": cfg.device_id,
            "username": username,
            "password": sas_token,
            "tls_context": ssl.create_default_context(),
        }

    def _token_stale(self, now: float | None = None) -> bool:
        if now is None:
            now = _now()
        return now - self._token_issued_at >= self._cfg.token_ttl_s * 0.9

    async def start(self) -> None:
        self._state = ConnectorState.RUNNING
        self._task = asyncio.create_task(
            self._run(), name=f"azure-iot-{self.connector_id}"
        )

    async def _run(self) -> None:
        backoff = _BACKOFF_INIT
        while True:
            try:
                token = generate_sas_token(
                    self._cfg.hostname,
                    self._cfg.device_id,
                    self._cfg.shared_access_key.get_secret_value(),
                    self._cfg.token_ttl_s,
                )
                self._token_issued_at = _now()
                async with aiomqtt.Client(
                    **self._client_kwargs(token)
                ) as client:
                    self._state = ConnectorState.RUNNING
                    backoff = _BACKOFF_INIT
                    _log.info(
                        "azure_iot_connected", connector_id=self.connector_id
                    )
                    await self._pump(client)
                # Token near expiry — fall through to rebuild the client
                # with a fresh SAS token.
                _log.info(
                    "azure_iot_token_refresh", connector_id=self.connector_id
                )
            except asyncio.CancelledError:
                return
            except Exception:
                self._state = ConnectorState.DEGRADED
                _log.exception(
                    "azure_iot_connection_lost",
                    connector_id=self.connector_id,
                    backoff=backoff,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _BACKOFF_MAX)

    async def _pump(self, client: aiomqtt.Client) -> None:
        """Drain the queue until the SAS token is past 90% of its TTL."""
        while not self._token_stale():
            try:
                batch = await asyncio.wait_for(
                    self._queue.get(), timeout=_POLL_INTERVAL_S
                )
            except asyncio.TimeoutError:
                continue
            for item in batch:
                await client.publish(
                    self._topic, json.dumps(item).encode(), qos=1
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
            "token_age_s": round(_now() - self._token_issued_at, 1),
        }

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return AzureIoTHubConnectorConfig.model_json_schema()

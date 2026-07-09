"""Tests for the Azure IoT Hub connector — SAS tokens, MQTT shaping,
and token-driven client rebuilds. Never hits the network."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import ssl
import urllib.parse

import pytest

from runpilot.config.schema import AzureIoTHubConnectorConfig
from runpilot.connectors import azure_iot_hub as mod

HOST = "myhub.azure-devices.net"
DEVICE = "edge-dev-01"
KEY_B64 = base64.b64encode(b"supersecret-device-key-0123456789").decode()
NOW = 1_700_000_000.0


def _cfg(ttl: int = 3600) -> AzureIoTHubConnectorConfig:
    return AzureIoTHubConnectorConfig(
        hostname=HOST,
        device_id=DEVICE,
        shared_access_key=KEY_B64,
        token_ttl_s=ttl,
    )


class FakeMQTTClient:
    """Stands in for aiomqtt.Client — records kwargs and publishes."""

    instances: list["FakeMQTTClient"] = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.published: list[tuple[str, bytes, int]] = []
        FakeMQTTClient.instances.append(self)

    async def __aenter__(self) -> "FakeMQTTClient":
        return self

    async def __aexit__(self, *exc) -> bool:
        return False

    async def publish(self, topic, payload, qos=0) -> None:
        self.published.append((topic, payload, qos))


@pytest.fixture
def fake_mqtt(monkeypatch):
    FakeMQTTClient.instances = []
    monkeypatch.setattr(mod.aiomqtt, "Client", FakeMQTTClient)
    monkeypatch.setattr(mod, "_POLL_INTERVAL_S", 0.01)
    return FakeMQTTClient


@pytest.fixture
def clock(monkeypatch):
    state = {"t": NOW}
    monkeypatch.setattr(mod, "_now", lambda: state["t"])
    return state


async def _wait_for(predicate, timeout=2.0):
    deadline = asyncio.get_event_loop().time() + timeout
    while not predicate():
        assert asyncio.get_event_loop().time() < deadline, "timed out"
        await asyncio.sleep(0.005)


# ── SAS token ──────────────────────────────────────────────────────


def test_sas_token_deterministic_and_valid_hmac():
    token = mod.generate_sas_token(HOST, DEVICE, KEY_B64, 3600, now=NOW)
    again = mod.generate_sas_token(HOST, DEVICE, KEY_B64, 3600, now=NOW)
    assert token == again  # deterministic with injected now

    resource = urllib.parse.quote_plus(f"{HOST}/devices/{DEVICE}")
    expiry = int(NOW) + 3600
    assert token.startswith(f"SharedAccessSignature sr={resource}&sig=")
    assert token.endswith(f"&se={expiry}")

    # Recompute the signature independently and compare.
    digest = hmac.new(
        base64.b64decode(KEY_B64),
        f"{resource}\n{expiry}".encode(),
        hashlib.sha256,
    ).digest()
    expected = urllib.parse.quote_plus(base64.b64encode(digest).decode())
    assert f"&sig={expected}&se=" in token


def test_sas_token_expiry_tracks_ttl():
    t1 = mod.generate_sas_token(HOST, DEVICE, KEY_B64, 60, now=NOW)
    t2 = mod.generate_sas_token(HOST, DEVICE, KEY_B64, 7200, now=NOW)
    assert t1.endswith(f"&se={int(NOW) + 60}")
    assert t2.endswith(f"&se={int(NOW) + 7200}")
    assert t1 != t2


# ── connection parameters ──────────────────────────────────────────


def test_client_kwargs_formats():
    conn = mod.AzureIoTHubConnector("az1", _cfg())
    kwargs = conn._client_kwargs("SharedAccessSignature sr=x&sig=y&se=1")
    assert kwargs["hostname"] == HOST
    assert kwargs["port"] == 8883
    assert kwargs["identifier"] == DEVICE
    assert kwargs["username"] == f"{HOST}/{DEVICE}/?api-version=2021-04-12"
    assert kwargs["password"].startswith("SharedAccessSignature ")
    assert isinstance(kwargs["tls_context"], ssl.SSLContext)


def test_topic_format():
    conn = mod.AzureIoTHubConnector("az1", _cfg())
    assert conn._topic == f"devices/{DEVICE}/messages/events/"


def test_config_schema_lists_required_fields():
    schema = mod.AzureIoTHubConnector.config_schema()
    assert {"hostname", "device_id", "shared_access_key"} <= set(
        schema["required"]
    )


# ── queue / publish shaping ────────────────────────────────────────


async def test_send_batch_publishes_json_qos1(fake_mqtt):
    conn = mod.AzureIoTHubConnector("az1", _cfg())
    await conn.start()
    try:
        await conn.send_batch(
            [{"tag_id": "temp", "value": 1.5}, {"tag_id": "rpm", "value": 9}]
        )
        await _wait_for(
            lambda: fake_mqtt.instances
            and len(fake_mqtt.instances[0].published) == 2
        )
    finally:
        await conn.stop()

    client = fake_mqtt.instances[0]
    topic, payload, qos = client.published[0]
    assert topic == f"devices/{DEVICE}/messages/events/"
    assert qos == 1
    assert json.loads(payload) == {"tag_id": "temp", "value": 1.5}
    assert json.loads(client.published[1][1]) == {"tag_id": "rpm", "value": 9}
    # client was built with a real SAS token as password
    assert client.kwargs["password"].startswith("SharedAccessSignature sr=")

    health = await conn.health()
    assert health["queue_depth"] == 0


# ── token refresh ──────────────────────────────────────────────────


def test_token_stale_threshold(clock):
    conn = mod.AzureIoTHubConnector("az1", _cfg(ttl=1000))
    conn._token_issued_at = NOW
    assert not conn._token_stale(now=NOW + 899)
    assert conn._token_stale(now=NOW + 900)  # exactly 90% of ttl
    assert conn._token_stale(now=NOW + 1000)


async def test_token_refresh_rebuilds_client(fake_mqtt, clock):
    conn = mod.AzureIoTHubConnector("az1", _cfg(ttl=1000))
    await conn.start()
    try:
        await _wait_for(lambda: len(fake_mqtt.instances) == 1)
        first_token = fake_mqtt.instances[0].kwargs["password"]

        # Jump past 90% of the TTL — the run loop must close the old
        # client and reconnect with a freshly signed token.
        clock["t"] = NOW + 901
        await _wait_for(lambda: len(fake_mqtt.instances) == 2)
        second_token = fake_mqtt.instances[1].kwargs["password"]

        assert first_token != second_token
        assert first_token.endswith(f"&se={int(NOW) + 1000}")
        assert second_token.endswith(f"&se={int(NOW) + 901 + 1000}")

        # New client still serves the queue.
        await conn.send_batch([{"tag_id": "t", "value": 2}])
        await _wait_for(lambda: fake_mqtt.instances[1].published)
        assert fake_mqtt.instances[1].published[0][2] == 1
    finally:
        await conn.stop()

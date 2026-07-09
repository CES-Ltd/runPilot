"""Tests for the GCP Pub/Sub output connector — no network, fake client."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from runpilot.config.schema import GCPPubSubConnectorConfig
from runpilot.connectors import gcp_pubsub as gcp_mod
from runpilot.connectors.base import ConnectorState
from runpilot.connectors.gcp_pubsub import GCPPubSubConnector

TOPIC_PATH = "projects/proj/topics/tele"


def _connector(**cfg_overrides) -> GCPPubSubConnector:
    cfg = GCPPubSubConnectorConfig(
        project="proj", topic="tele", **cfg_overrides
    )
    conn = GCPPubSubConnector("ps1", cfg)
    client = MagicMock()
    client.publish.return_value = MagicMock()  # resolved future
    conn._client = client
    conn._topic_path = TOPIC_PATH
    return conn


async def test_send_batch_publishes_json_per_item():
    conn = _connector()
    batch = [{"tag_id": "temp", "value": 1.5}, {"tag_id": "rpm", "value": 2}]
    await conn.send_batch(batch)

    assert conn._client.publish.call_count == 2
    for call, item in zip(conn._client.publish.call_args_list, batch):
        topic, data = call.args
        assert topic == TOPIC_PATH
        assert json.loads(data.decode()) == item
        assert "ordering_key" not in call.kwargs  # not configured
    # futures are resolved (that's where publish failures surface)
    conn._client.publish.return_value.result.assert_called_with(timeout=30)
    assert conn._client.publish.return_value.result.call_count == 2


async def test_send_batch_sets_ordering_key_from_field():
    conn = _connector(ordering_key_field="tag_id")
    await conn.send_batch([{"tag_id": "temp", "value": 1}, {"value": 2}])

    calls = conn._client.publish.call_args_list
    assert calls[0].kwargs["ordering_key"] == "temp"
    assert calls[1].kwargs["ordering_key"] == ""  # missing field -> ""


async def test_send_batch_raises_when_a_future_fails():
    conn = _connector()
    ok = MagicMock()
    bad = MagicMock()
    bad.result.side_effect = RuntimeError("publish rejected")
    conn._client.publish.side_effect = [ok, bad]

    with pytest.raises(RuntimeError, match="publish rejected"):
        await conn.send_batch([{"value": 1}, {"value": 2}])


async def test_start_enables_ordering_iff_configured(monkeypatch):
    fake_cls = MagicMock()
    fake_cls.return_value.topic_path.return_value = TOPIC_PATH
    monkeypatch.setattr(gcp_mod, "PublisherClient", fake_cls)

    cfg = GCPPubSubConnectorConfig(
        project="proj", topic="tele", ordering_key_field="tag_id"
    )
    conn = GCPPubSubConnector("ps1", cfg)
    await conn.start()
    opts = fake_cls.call_args.kwargs["publisher_options"]
    assert opts.enable_message_ordering is True
    fake_cls.return_value.topic_path.assert_called_with("proj", "tele")
    assert conn._topic_path == TOPIC_PATH
    assert conn.state == ConnectorState.RUNNING

    fake_cls.reset_mock()
    plain = GCPPubSubConnector(
        "ps2", GCPPubSubConnectorConfig(project="proj", topic="tele")
    )
    await plain.start()
    fake_cls.assert_called_once_with()  # no ordering options


async def test_stop_is_best_effort():
    conn = _connector()
    client = conn._client
    client.stop.side_effect = RuntimeError("already stopped")
    await conn.stop()  # must not raise
    client.stop.assert_called_once()
    assert conn._client is None
    assert conn.state == ConnectorState.DRAINING


async def test_health_shape():
    conn = _connector()
    conn._state = ConnectorState.RUNNING
    health = await conn.health()
    assert health == {
        "connector_id": "ps1",
        "state": "running",
        "topic": TOPIC_PATH,
    }


def test_config_schema_has_fields():
    props = GCPPubSubConnector.config_schema()["properties"]
    assert {"project", "topic", "ordering_key_field"} <= set(props)

"""Tests for asset-tag bindings, asset CRUD, UNS publisher, contextualize."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from runpilot.api.app import create_app
from runpilot.config.schema import Role, RunPilotConfig
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.models.asset import Asset, TagBinding, TagClass
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB
from tests.test_api import _reopen_mt

CONFIG = {
    "devices": [{
        "id": "d1", "name": "Dev", "driver": "modbus_tcp", "host": "h",
        "poll_groups": [{"name": "g", "tags": [
            {"name": "temp", "address": "40001", "unit": "C"},
            {"name": "kw", "address": "40003", "unit": "kW"},
        ]}],
    }],
    "security": {"auth_enabled": True},
    "uns": {"enabled": True, "connector_id": "mq"},
}


@pytest.fixture()
def bind_client(tmp_path):
    config = RunPilotConfig.model_validate(CONFIG)
    asset_db = AssetDB(tmp_path / "assets.db")
    asset_db.connect()
    asset_db._conn = _reopen_mt(asset_db._conn, asset_db.db_path)
    ts_db = TimeSeriesDB(tmp_path / "ts.duckdb")
    ts_db.connect()
    auth_db = AuthDB(tmp_path / "auth.db", session_ttl_s=3600)
    auth_db.connect()
    auth_db._conn = _reopen_mt(auth_db._conn, auth_db.db_path)
    audit = AuditLog(tmp_path / "audit.db")
    audit.connect()
    audit._conn = _reopen_mt(audit._conn, audit.db_path)
    auth_db.create_user("eng", "engineer12345!", Role.engineer)
    # a small tree: plant -> line -> equipment
    asset_db.create_asset(Asset(id="plant", asset_type="plant", name="Plant 1"))
    asset_db.create_asset(Asset(
        id="line-1", parent_id="plant", asset_type="line", name="Line 1",
    ))
    asset_db.create_asset(Asset(
        id="eq-1", parent_id="line-1", asset_type="equipment", name="Filler F1",
    ))
    app = create_app(config, asset_db, ts_db, auth_db, audit)
    client = TestClient(app)
    yield client, asset_db, audit
    for db in (asset_db, ts_db, auth_db, audit):
        db.close()


def _auth(client):
    token = client.post(
        "/login", json={"username": "eng", "password": "engineer12345!"}
    ).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_binding_crud(bind_client):
    client, asset_db, audit = bind_client
    h = _auth(client)
    resp = client.put("/api/assets/eq-1/bindings", json={"bindings": [
        {"device_id": "d1", "tag_name": "temp", "tag_class": "temperature"},
        {"device_id": "d1", "tag_name": "kw", "tag_class": "power_kw"},
    ]}, headers=h)
    assert resp.status_code == 200
    got = client.get("/api/assets/bindings", headers=h).json()
    assert len(got["bindings"]) == 2
    assert "power_kw" in got["classes"]
    # rebind moves the tag to another asset (upsert on device+tag)
    client.put("/api/assets/line-1/bindings", json={"bindings": [
        {"device_id": "d1", "tag_name": "kw", "tag_class": "power_kw"},
    ]}, headers=h)
    by_tag = {b.tag_name: b for b in asset_db.list_bindings()}
    assert by_tag["kw"].asset_id == "line-1"
    # delete
    assert client.delete(
        "/api/assets/bindings/d1/kw", headers=h
    ).status_code == 200
    assert len(asset_db.list_bindings()) == 1
    assert any(e.action == "binding_save" for e in audit.query())


def test_binding_validation(bind_client):
    client, *_ = bind_client
    h = _auth(client)
    assert client.put("/api/assets/ghost/bindings", json={"bindings": [
        {"device_id": "d1", "tag_name": "temp"},
    ]}, headers=h).status_code == 404
    resp = client.put("/api/assets/eq-1/bindings", json={"bindings": [
        {"device_id": "d1", "tag_name": "nope"},
    ]}, headers=h)
    assert resp.status_code == 400 and "unknown tag" in resp.json()["detail"]


def test_asset_crud_guards(bind_client):
    client, asset_db, _ = bind_client
    h = _auth(client)
    # unknown parent rejected
    assert client.put("/api/assets/new-eq", json={"asset": {
        "id": "new-eq", "parent_id": "ghost", "asset_type": "equipment",
        "name": "X",
    }}, headers=h).status_code == 400
    # create + set ideal rate metadata
    assert client.put("/api/assets/new-eq", json={"asset": {
        "id": "new-eq", "parent_id": "line-1", "asset_type": "equipment",
        "name": "X", "metadata": {"ideal_rate_per_min": 100},
    }}, headers=h).status_code == 200
    assert asset_db.get_asset("new-eq").metadata["ideal_rate_per_min"] == 100
    # cannot delete an asset with children
    assert client.delete("/api/assets/line-1", headers=h).status_code == 400
    assert client.delete("/api/assets/new-eq", headers=h).status_code == 200


# ── UNS publisher ────────────────────────────────────────────────────

class _CapturingManager:
    def __init__(self):
        self.batches = []

    async def push(self, batch):
        self.batches.append(batch)


async def test_uns_publisher_paths(bind_client, tmp_path):
    from runpilot.config.schema import MQTTConnectorConfig
    from runpilot.drivers.base import Quality, TagReading
    from runpilot.pipeline.uns import UNSPublisher

    client, asset_db, _ = bind_client
    asset_db.save_binding(TagBinding(
        asset_id="eq-1", device_id="d1", tag_name="temp",
        tag_class=TagClass.temperature,
    ))
    config = RunPilotConfig.model_validate(CONFIG)
    mgr = _CapturingManager()
    uns = UNSPublisher(bus=None, asset_db=asset_db,
                       connectors={"mq": mgr}, config=config)
    uns.reload_bindings()

    def reading(tag):
        return TagReading.now(
            tag_id=tag, value=1.0, raw_value=1.0, quality=Quality.GOOD,
            unit="C", data_type="float32", device_id="d1", sequence=1,
        )

    await uns.on_reading(reading("temp"))
    await uns.on_reading(reading("unbound"))  # skipped
    await uns._flush()
    assert len(mgr.batches) == 1 and len(mgr.batches[0]) == 1
    item = mgr.batches[0][0]
    assert item["uns_path"] == "plant-1/line-1/filler-f1/temp"
    # zero-connector-change contract: MQTT topic template consumes the path
    tpl = MQTTConnectorConfig(topic_template="{uns_path}")
    assert tpl.topic_template.format_map(item) == item["uns_path"]


# ── AI contextualize ─────────────────────────────────────────────────

def test_contextualize_propose_and_apply(bind_client):
    import json as _json

    from runpilot.ai.llm.provider import ChatResult
    from tests.test_agent import FakeChatLLM

    client, asset_db, _ = bind_client
    h = _auth(client)
    app = client.app
    proposal = _json.dumps({
        "assets": [
            {"id": "area-u", "parent_id": "plant", "asset_type": "area",
             "name": "Utilities"},
        ],
        "bindings": [
            {"asset_id": "area-u", "device_id": "d1", "tag_name": "kw",
             "tag_class": "power_kw"},
        ],
    })
    # first response invalid (unknown tag) → retry succeeds
    bad = _json.dumps({"assets": [], "bindings": [
        {"asset_id": "plant", "device_id": "d1", "tag_name": "ghost"},
    ]})
    app.state.llm = FakeChatLLM(app.state.config.ai, [
        ChatResult(content=bad), ChatResult(content=proposal),
    ])
    resp = client.post("/api/ai/contextualize", json={}, headers=h)
    assert resp.status_code == 200
    assert resp.json()["applied"] is False
    assert asset_db.get_asset("area-u") is None  # proposal only

    app.state.llm = FakeChatLLM(app.state.config.ai,
                                [ChatResult(content=proposal)])
    resp = client.post("/api/ai/contextualize", json={"apply": True}, headers=h)
    assert resp.status_code == 200 and resp.json()["applied"] is True
    assert asset_db.get_asset("area-u") is not None
    assert any(b.tag_name == "kw" for b in asset_db.list_bindings("area-u"))

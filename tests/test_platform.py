"""Tests for the self-sufficiency layer: device/connector/user management,
system status, metrics, config import/export."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from runpilot.api.app import create_app
from runpilot.config.schema import Role, RunPilotConfig
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB
from tests.test_api import _reopen_mt

CONFIG = {
    "devices": [{
        "id": "d1", "name": "Dev", "driver": "modbus_tcp", "host": "h",
        "poll_groups": [{"name": "g", "tags": [
            {"name": "temp", "address": "40001", "unit": "C"},
        ]}],
    }],
    "connectors": [{
        "id": "mqtt-out", "type": "mqtt", "mqtt": {"broker": "localhost"},
    }],
    "security": {"auth_enabled": True},
}


@pytest.fixture()
def plat(tmp_path):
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
    auth_db.create_user("boss", "admin12345678!", Role.admin)
    auth_db.create_user("eng", "engineer12345!", Role.engineer)
    auth_db.create_user("view", "viewer1234567!", Role.viewer)
    # seed the store like runtime.load_managed_config does
    for d in config.devices:
        asset_db.save_device(d)
    for c in config.connectors:
        asset_db.save_connector(c)
    app = create_app(config, asset_db, ts_db, auth_db, audit)
    client = TestClient(app)
    yield client, asset_db, auth_db, audit
    for db in (asset_db, ts_db, auth_db, audit):
        db.close()


def _auth(client, user="boss", pw="admin12345678!"):
    token = client.post(
        "/login", json={"username": user, "password": pw}
    ).json()["token"]
    return {"Authorization": f"Bearer {token}"}


# ── Device CRUD ─────────────────────────────────────────────────────

NEW_DEV = {
    "id": "d2", "name": "New PLC", "driver": "s7", "host": "10.0.0.5",
    "extra": {"rack": 0, "slot": 1},
}


def test_device_crud_and_audit(plat):
    client, asset_db, _, audit = plat
    h = _auth(client)
    resp = client.put("/api/devices/d2", json={"config": NEW_DEV}, headers=h)
    assert resp.status_code == 200
    assert resp.json()["applied"] is False  # no driver manager in test app
    # store + shared config updated
    assert {d.id for d in asset_db.list_devices()} == {"d1", "d2"}
    listed = client.get("/api/devices", headers=h).json()["devices"]
    assert {d["config"]["id"] for d in listed} == {"d1", "d2"}
    assert any(e.action == "device_save" for e in audit.query())
    # port default filled by the schema validator (s7 → 102)
    assert resp.json()["config"]["port"] == 102
    # delete
    assert client.delete("/api/devices/d2", headers=h).status_code == 200
    assert client.delete("/api/devices/d2", headers=h).status_code == 404


def test_device_rbac_and_validation(plat):
    client, *_ = plat
    # viewer can read but not write
    hv = _auth(client, "view", "viewer1234567!")
    assert client.get("/api/devices", headers=hv).status_code == 200
    assert client.put(
        "/api/devices/d9", json={"config": {**NEW_DEV, "id": "d9"}}, headers=hv
    ).status_code == 403
    # engineer can write
    he = _auth(client, "eng", "engineer12345!")
    assert client.put(
        "/api/devices/d9", json={"config": {**NEW_DEV, "id": "d9"}}, headers=he
    ).status_code == 200
    # id mismatch + invalid config
    assert client.put(
        "/api/devices/other", json={"config": NEW_DEV}, headers=he
    ).status_code == 400
    assert client.put(
        "/api/devices/bad", json={"config": {"id": "bad"}}, headers=he
    ).status_code == 422


def test_driver_schemas_endpoint(plat):
    client, *_ = plat
    h = _auth(client, "view", "viewer1234567!")
    drivers = client.get("/api/devices/schemas", headers=h).json()["drivers"]
    assert set(drivers) >= {"opcua", "modbus_tcp", "s7", "fins", "mqtt"}
    assert any(f["name"] == "extra.rack" for f in drivers["s7"]["fields"])


def test_csv_tag_import(plat):
    client, asset_db, *_ = plat
    h = _auth(client)
    csv_text = (
        "name,address,data_type,scale_factor,unit,writable\n"
        "speed,40010,uint16,0.1,rpm,\n"
        "run_cmd,00001,bool,,,true\n"
    )
    resp = client.post(
        "/api/devices/d1/tags/csv",
        json={"csv": csv_text, "poll_group": "imported"},
        headers=h,
    )
    assert resp.status_code == 200
    assert resp.json()["imported"] == 2
    dev = next(d for d in asset_db.list_devices() if d.id == "d1")
    imported = next(g for g in dev.poll_groups if g.name == "imported")
    by_name = {t.name: t for t in imported.tags}
    assert by_name["speed"].scale_factor == 0.1
    assert by_name["run_cmd"].writable is True
    # bad csv
    assert client.post(
        "/api/devices/d1/tags/csv", json={"csv": "foo,bar\n1,2\n"}, headers=h
    ).status_code == 400


def test_device_test_endpoint_unreachable(plat):
    client, *_ = plat
    h = _auth(client)
    resp = client.post("/api/devices/d1/test", headers=h)
    assert resp.status_code == 200
    assert resp.json()["ok"] is False  # host "h" is unreachable


# ── Connector CRUD ──────────────────────────────────────────────────

def test_connector_crud_and_types(plat):
    client, asset_db, *_ = plat
    h = _auth(client)
    types = client.get("/api/connectors/types", headers=h).json()["types"]
    assert set(types) >= {
        "mqtt", "http_webhook", "kafka", "azure_eventhub", "kinesis",
        "azure_iot_hub", "gcp_pubsub", "s3", "timescale", "influxdb",
        "sparkplug_b",
    }
    new_c = {
        "id": "kafka-out", "type": "kafka", "enabled": False,
        "kafka": {"bootstrap_servers": "k:9092", "topic": "t"},
    }
    resp = client.put(
        "/api/connectors/kafka-out", json={"config": new_c}, headers=h
    )
    assert resp.status_code == 200
    assert {c.id for c in asset_db.list_connectors()} == {"mqtt-out", "kafka-out"}
    listed = client.get("/api/connectors", headers=h).json()["connectors"]
    assert len(listed) == 2
    assert client.delete("/api/connectors/kafka-out", headers=h).status_code == 200
    # missing sub-config rejected by the model validator
    assert client.put(
        "/api/connectors/x", json={"config": {"id": "x", "type": "kafka"}},
        headers=h,
    ).status_code == 422


# ── Users ───────────────────────────────────────────────────────────

def test_user_management(plat):
    client, _, auth_db, audit = plat
    h = _auth(client)
    # engineer forbidden
    he = _auth(client, "eng", "engineer12345!")
    assert client.get("/api/users", headers=he).status_code == 403
    # create
    resp = client.post("/api/users", json={
        "username": "op1", "password": "operator12345!", "role": "operator",
    }, headers=h)
    assert resp.status_code == 201
    uid = resp.json()["id"]
    assert client.post("/api/users", json={
        "username": "op1", "password": "operator12345!", "role": "operator",
    }, headers=h).status_code == 409
    assert client.post("/api/users", json={
        "username": "x", "password": "short", "role": "viewer",
    }, headers=h).status_code == 400
    # role change resets sessions
    assert client.put(
        f"/api/users/{uid}/role", json={"role": "engineer"}, headers=h
    ).status_code == 200
    assert auth_db.get_user(uid).role == Role.engineer
    # last-admin guards
    boss = next(u for u in auth_db.list_users() if u.username == "boss")
    assert client.put(
        f"/api/users/{boss.id}/role", json={"role": "viewer"}, headers=h
    ).status_code == 400
    assert client.delete(f"/api/users/{boss.id}", headers=h).status_code == 400
    # delete
    assert client.delete(f"/api/users/{uid}", headers=h).status_code == 200
    assert any(e.action == "user_create" for e in audit.query())


def test_self_password_change(plat):
    client, _, auth_db, _ = plat
    h = _auth(client, "view", "viewer1234567!")
    assert client.post("/api/users/me/password", json={
        "current_password": "wrong", "new_password": "newpassword123!",
    }, headers=h).status_code == 403
    assert client.post("/api/users/me/password", json={
        "current_password": "viewer1234567!", "new_password": "newpassword123!",
    }, headers=h).status_code == 200
    assert auth_db.authenticate("view", "newpassword123!") is not None
    # old sessions invalidated
    assert client.get("/api/assets", headers=h).status_code == 401


# ── System + metrics + config I/O ───────────────────────────────────

def test_system_and_metrics(plat):
    client, *_ = plat
    h = _auth(client, "view", "viewer1234567!")
    s = client.get("/api/system", headers=h).json()
    assert s["devices"][0]["id"] == "d1"
    assert "uptime_s" in s and "disk" in s
    m = client.get("/metrics", headers=h)
    assert m.status_code == 200
    assert 'runpilot_device_connected{device="d1"' in m.text
    # unauthenticated scrape denied (fresh client: no session cookie)
    assert TestClient(client.app).get("/metrics").status_code == 401


def test_backup_requires_admin(plat):
    client, *_ = plat
    he = _auth(client, "eng", "engineer12345!")
    assert client.post("/api/system/backup", headers=he).status_code == 403
    h = _auth(client)
    resp = client.post("/api/system/backup", headers=h)
    assert resp.status_code == 200
    assert len(resp.json()["backups"]) == 3


def test_config_export_import_roundtrip(plat):
    client, asset_db, *_ = plat
    h = _auth(client)
    exported = client.get("/api/system/config/export", headers=h)
    assert exported.status_code == 200
    assert "devices:" in exported.text
    # import a config with one extra device
    extra = exported.text.replace(
        "devices:",
        "devices:\n- id: d-imported\n  name: Imported\n"
        "  driver: fins\n  host: 10.1.1.2\n",
        1,
    )
    resp = client.post(
        "/api/system/config/import", json={"yaml": extra}, headers=h
    )
    assert resp.status_code == 200
    assert resp.json()["imported"]["devices"] == 2
    assert "d-imported" in {d.id for d in asset_db.list_devices()}
    # garbage rejected
    assert client.post(
        "/api/system/config/import", json={"yaml": "devices: [{id: x}]"},
        headers=h,
    ).status_code == 422


# ── Ollama model selector ───────────────────────────────────────────

class _FakeAsyncClient:
    """Stands in for httpx.AsyncClient in the ollama models route."""

    models = [{"name": "llama3:latest"}, {"name": "gemma3:4b"}]
    fail = False

    def __init__(self, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url):
        import types

        if _FakeAsyncClient.fail:
            raise ConnectionError("down")
        return types.SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"models": _FakeAsyncClient.models},
        )


def test_ollama_models_endpoint(plat, monkeypatch):
    import httpx

    client, *_ = plat
    h = _auth(client)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    _FakeAsyncClient.fail = False
    resp = client.get("/api/ai/ollama/models", headers=h)
    assert resp.status_code == 200
    assert resp.json()["models"] == ["llama3:latest", "gemma3:4b"]
    _FakeAsyncClient.fail = True
    assert client.get("/api/ai/ollama/models", headers=h).status_code == 502


def test_set_provider_model_and_primary(plat):
    client, _, _, audit = plat
    h = _auth(client)
    cfg = client.app.state.config.ai.llm
    # synthesized legacy config has providers [local, cloud]... default has
    # no cloud → at least "local" exists
    pid = cfg.providers[0].id
    resp = client.post(f"/api/ai/providers/{pid}/model", json={
        "model": "llama3:latest", "make_primary": True,
    }, headers=h)
    assert resp.status_code == 200
    assert cfg.providers[0].model == "llama3:latest"
    assert cfg.chain[0] == pid
    assert resp.json()["persisted"] is False
    assert any(e.action == "llm_model_change" for e in audit.query())
    # guards
    assert client.post("/api/ai/providers/ghost/model",
                       json={"model": "x"}, headers=h).status_code == 404
    assert client.post(f"/api/ai/providers/{pid}/model",
                       json={}, headers=h).status_code == 400
    hv = _auth(client, "view", "viewer1234567!")
    assert client.post(f"/api/ai/providers/{pid}/model",
                       json={"model": "x"}, headers=hv).status_code == 403

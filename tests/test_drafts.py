"""Tests for auto-save drafts + notebook data-point helpers."""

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
        "id": "line-1", "name": "Line", "driver": "modbus_tcp", "host": "h",
        "poll_groups": [{"name": "g", "tags": [
            {"name": "motor_temp", "address": "40001", "unit": "celsius"},
            {"name": "vibration", "address": "40003", "unit": "mm/s"},
        ]}],
    }],
    "security": {"auth_enabled": True},
}


@pytest.fixture()
def client(tmp_path):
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
    auth_db.create_user("view", "viewer1234567!", Role.viewer)
    app = create_app(config, asset_db, ts_db, auth_db, audit)
    c = TestClient(app)
    yield c
    for db in (asset_db, ts_db, auth_db, audit):
        db.close()


def _auth(c, user="eng", pw="engineer12345!"):
    token = c.post(
        "/login", json={"username": user, "password": pw}
    ).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_draft_crud_and_list(client):
    h = _auth(client)
    data = {"nodes": [{"id": "n1"}], "meta": {"id": "wf1", "name": "Temp"}}
    r = client.put("/api/drafts/wf-new-123", json={
        "kind": "workflow", "name": "temp draft", "data": data,
    }, headers=h)
    assert r.status_code == 200 and r.json()["updated_at"]
    lst = client.get("/api/drafts?kind=workflow", headers=h).json()["drafts"]
    assert lst[0]["key"] == "wf-new-123" and lst[0]["name"] == "temp draft"
    got = client.get("/api/drafts/wf-new-123", headers=h).json()
    assert got["data"] == data
    assert client.delete("/api/drafts/wf-new-123", headers=h).status_code == 200
    assert client.get("/api/drafts/wf-new-123", headers=h).status_code == 404


def test_draft_validation_and_rbac(client):
    h = _auth(client)
    # bad kind / missing data
    assert client.put("/api/drafts/x", json={"kind": "nope", "data": {}},
                      headers=h).status_code == 400
    assert client.put("/api/drafts/x", json={"kind": "workflow"},
                      headers=h).status_code == 400
    # bad key
    assert client.put("/api/drafts/Bad Key", json={
        "kind": "workflow", "data": {}}, headers=h).status_code == 400
    # viewer cannot write drafts, but can read
    hv = _auth(client, "view", "viewer1234567!")
    assert client.put("/api/drafts/y", json={"kind": "workflow", "data": {}},
                      headers=hv).status_code == 403
    assert client.get("/api/drafts?kind=workflow", headers=hv).status_code == 200


def test_notebook_datapoint_helpers(client):
    h = _auth(client)
    # tags() returns configured tag ids
    r = client.post("/api/code/run", json={
        "session_id": "s1", "source": "sorted(tags())",
    }, headers=h)
    assert r.json()["result"] == ["motor_temp", "vibration"]
    # latest() returns None when the live cache is empty (no runtime)
    r2 = client.post("/api/code/run", json={
        "session_id": "s1", "source": "latest('motor_temp')",
    }, headers=h)
    assert r2.json()["result"] is None
    # history() runs (empty historian → empty list)
    r3 = client.post("/api/code/run", json={
        "session_id": "s1", "source": "history('motor_temp', 1)",
    }, headers=h)
    assert r3.json()["error"] is None
    assert isinstance(r3.json()["result"], (list, type(None)))

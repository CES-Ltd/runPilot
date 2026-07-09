"""Tests for dashboards: store, CRUD API, RBAC, validation, seeding."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from runpilot.api.app import create_app
from runpilot.config.schema import DashboardConfig, Role, RunPilotConfig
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
    "security": {"auth_enabled": True},
}

DASH = {
    "id": "line-1", "name": "Line 1",
    "tiles": [
        {"id": "a", "type": "value", "tag": "d1.temp",
         "layout": {"x": 0, "y": 0, "w": 3, "h": 2}},
        {"id": "b", "type": "alarm_list", "layout": {"x": 3, "y": 0, "w": 6, "h": 2}},
    ],
}


@pytest.fixture()
def dash_client(tmp_path):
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
    client = TestClient(app)
    yield client, asset_db, audit
    for db in (asset_db, ts_db, auth_db, audit):
        db.close()


def _auth(client, user="eng", pw="engineer12345!"):
    token = client.post(
        "/login", json={"username": user, "password": pw}
    ).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_dashboard_crud_and_audit(dash_client):
    client, asset_db, audit = dash_client
    h = _auth(client)
    assert client.put(
        "/api/dashboards/line-1", json={"config": DASH}, headers=h
    ).status_code == 200
    got = client.get("/api/dashboards/line-1", headers=h).json()
    assert got["name"] == "Line 1" and len(got["tiles"]) == 2
    listed = client.get("/api/dashboards", headers=h).json()["dashboards"]
    assert [d["id"] for d in listed] == ["line-1"]
    assert any(e.action == "dashboard_save" for e in audit.query())
    assert client.delete("/api/dashboards/line-1", headers=h).status_code == 200
    assert client.delete("/api/dashboards/line-1", headers=h).status_code == 404


def test_dashboard_rbac(dash_client):
    client, *_ = dash_client
    hv = _auth(client, "view", "viewer1234567!")
    # viewer holds view_dashboard → can read
    assert client.get("/api/dashboards", headers=hv).status_code == 200
    # but not write
    assert client.put(
        "/api/dashboards/x", json={"config": {**DASH, "id": "x"}}, headers=hv
    ).status_code == 403


def test_dashboard_validation(dash_client):
    client, *_ = dash_client
    h = _auth(client)
    # id mismatch
    assert client.put(
        "/api/dashboards/other", json={"config": DASH}, headers=h
    ).status_code == 400
    # unknown tag
    bad = {**DASH, "tiles": [{"id": "a", "type": "value", "tag": "d1.ghost"}]}
    resp = client.put("/api/dashboards/line-1", json={"config": bad}, headers=h)
    assert resp.status_code == 400 and "unknown tag" in resp.json()["detail"]
    # live tile without tag
    bad = {**DASH, "tiles": [{"id": "a", "type": "gauge"}]}
    assert client.put(
        "/api/dashboards/line-1", json={"config": bad}, headers=h
    ).status_code == 400
    # duplicate tile ids
    bad = {**DASH, "tiles": [
        {"id": "a", "type": "alarm_list"}, {"id": "a", "type": "alarm_list"},
    ]}
    assert client.put(
        "/api/dashboards/line-1", json={"config": bad}, headers=h
    ).status_code == 400
    # layout out of range
    bad = {**DASH, "tiles": [{"id": "a", "type": "alarm_list",
                              "layout": {"x": 20, "w": 3, "h": 2}}]}
    assert client.put(
        "/api/dashboards/line-1", json={"config": bad}, headers=h
    ).status_code == 400
    # bad tile type → pydantic 422
    bad = {**DASH, "tiles": [{"id": "a", "type": "pie3d"}]}
    assert client.put(
        "/api/dashboards/line-1", json={"config": bad}, headers=h
    ).status_code == 422


def test_dashboard_seeding_store_wins(tmp_path):
    from runpilot.runtime import load_managed_config

    cfg = RunPilotConfig.model_validate({
        **CONFIG,
        "dashboards": [{"id": "seeded", "name": "Seeded", "tiles": []}],
    })
    db = AssetDB(tmp_path / "a.db")
    db.connect()
    load_managed_config(cfg, db)
    assert [d.id for d in db.list_dashboards()] == ["seeded"]
    # user edit survives a second seed pass
    edited = DashboardConfig(id="seeded", name="Renamed", tiles=[])
    db.save_dashboard(edited)
    load_managed_config(cfg, db)
    assert db.list_dashboards()[0].name == "Renamed"
    db.close()

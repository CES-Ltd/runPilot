"""Tests for REST API."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from starlette.testclient import TestClient

from runpilot.api.app import create_app
from runpilot.config.schema import Role, RunPilotConfig
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.models.asset import Asset, AssetType
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB


def _reopen_mt(conn, db_path):
    """Re-open SQLite conn with check_same_thread=False for TestClient."""
    import sqlite3
    conn.close()
    new = sqlite3.connect(str(db_path), check_same_thread=False)
    new.row_factory = sqlite3.Row
    return new


@pytest.fixture()
def app_client(tmp_path):
    config = RunPilotConfig(security={"auth_enabled": True})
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

    auth_db.create_user("admin", "admin1234567!", Role.admin)
    auth_db.create_user("viewer", "viewer1234567!", Role.viewer)

    app = create_app(config, asset_db, ts_db, auth_db, audit)
    client = TestClient(app)
    yield client, auth_db, asset_db, ts_db

    asset_db.close()
    ts_db.close()
    auth_db.close()
    audit.close()


def _login(client, username="admin", password="admin1234567!"):
    resp = client.post("/login", json={"username": username, "password": password})
    return resp.json()["token"]


def test_health(app_client):
    client, *_ = app_client
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_version(app_client):
    client, *_ = app_client
    resp = client.get("/version")
    assert resp.status_code == 200
    assert "version" in resp.json()


def test_login_success(app_client):
    client, *_ = app_client
    resp = client.post(
        "/login",
        json={"username": "admin", "password": "admin1234567!"},
    )
    assert resp.status_code == 200
    assert "token" in resp.json()


def test_login_failure(app_client):
    client, *_ = app_client
    resp = client.post("/login", json={"username": "admin", "password": "wrong"})
    assert resp.status_code == 401


def test_unauthenticated_returns_401(app_client):
    client, *_ = app_client
    resp = client.get("/me")
    assert resp.status_code == 401


def test_me_authenticated(app_client):
    client, *_ = app_client
    token = _login(client)
    resp = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert resp.json()["username"] == "admin"


def test_logout(app_client):
    client, *_ = app_client
    token = _login(client)
    resp = client.post("/logout", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    resp = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_assets_list(app_client):
    client, _, asset_db, _ = app_client
    asset_db.create_asset(Asset(
        id="plant-1", asset_type=AssetType.plant, name="Factory",
    ))
    token = _login(client)
    resp = client.get("/api/assets", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert len(resp.json()) == 1


def test_asset_detail(app_client):
    client, _, asset_db, _ = app_client
    asset_db.create_asset(Asset(id="p1", asset_type=AssetType.plant, name="Plant"))
    asset_db.create_asset(Asset(
        id="a1", parent_id="p1",
        asset_type=AssetType.area, name="Area1",
    ))
    token = _login(client)
    resp = client.get("/api/assets/p1", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["asset"]["id"] == "p1"
    assert len(data["children"]) == 1


def test_sensor_history(app_client):
    client, _, _, ts_db = app_client
    ts_db.insert_readings([{
        "timestamp": datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc),
        "tag_id": "temp-1", "device_id": "d1",
        "value": 25.5, "raw_value": 25.5, "quality": "good", "unit": "C",
    }])
    token = _login(client)
    resp = client.get(
        "/api/sensors/temp-1/history",
        params={"start": "2025-01-01T00:00:00", "end": "2025-01-02T00:00:00"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    assert len(resp.json()) == 1


def test_alarms_list(app_client):
    client, _, asset_db, _ = app_client
    asset_db.conn.execute(
        "INSERT INTO alarms (id, tag_id, device_id, severity, category, message, "
        "trigger_value, threshold, state, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("a1", "t1", "d1", "high", "process", "Over temp", 150, 100,
         "active", datetime.now(timezone.utc).isoformat()),
    )
    asset_db.conn.commit()
    token = _login(client)
    resp = client.get("/api/alarms", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    assert len(resp.json()) == 1


def test_alarm_acknowledge(app_client):
    client, _, asset_db, _ = app_client
    asset_db.conn.execute(
        "INSERT INTO alarms (id, tag_id, device_id, severity, category, message, "
        "trigger_value, threshold, state, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("a2", "t1", "d1", "high", "process", "Over temp", 150, 100,
         "active", datetime.now(timezone.utc).isoformat()),
    )
    asset_db.conn.commit()
    token = _login(client)
    resp = client.post(
        "/api/alarms/a2/acknowledge",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    row = asset_db.conn.execute("SELECT state FROM alarms WHERE id = 'a2'").fetchone()
    assert row["state"] == "acknowledged"

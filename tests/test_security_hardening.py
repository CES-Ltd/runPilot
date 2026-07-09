"""Tests for security hardening — auth bypass, RBAC, brute force, path traversal."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest
from starlette.testclient import TestClient

from runpilot.api.app import create_app
from runpilot.config.schema import Role, RunPilotConfig
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.models.alarm import Alarm, AlarmState
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB
from runpilot.security.middleware import _normalize_path


def _reopen_mt(conn, db_path):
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
    auth_db.create_user("operator", "operator12345!", Role.operator)

    app = create_app(config, asset_db, ts_db, auth_db, audit)
    client = TestClient(app)
    yield client, auth_db, asset_db
    asset_db.close()
    ts_db.close()
    auth_db.close()
    audit.close()


def _login(client, username="admin", password="admin1234567!"):
    resp = client.post("/login", json={"username": username, "password": password})
    return resp.json()["token"]


# ── Path normalization tests ──────────────────────────────────────


def test_normalize_trailing_slash():
    assert _normalize_path("/health/") == "/health"


def test_normalize_double_slash():
    assert _normalize_path("//health") == "/health"


def test_normalize_root_unchanged():
    assert _normalize_path("/") == "/"


def test_auth_bypass_trailing_slash(app_client):
    client, *_ = app_client
    resp = client.get("/me/")
    assert resp.status_code == 401


def test_auth_bypass_double_slash(app_client):
    client, *_ = app_client
    # explicit base URL: a bare "//me" is parsed by httpx as scheme-relative
    # (host "me"), never reaching the app with the double-slash path
    resp = client.get("http://testserver//me")
    assert resp.status_code == 401


# ── RBAC tests ────────────────────────────────────────────────────


def test_viewer_denied_alarm_ack(app_client):
    client, auth_db, asset_db = app_client
    asset_db.conn.execute(
        "INSERT INTO alarms (id, tag_id, device_id, severity, category, message, "
        "trigger_value, threshold, state, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("a1", "t1", "d1", "high", "process", "Over temp", 150, 100,
         "active", datetime.now(timezone.utc).isoformat()),
    )
    asset_db.conn.commit()
    token = _login(client, "viewer", "viewer1234567!")
    resp = client.post(
        "/api/alarms/a1/acknowledge",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403


def test_operator_allowed_alarm_ack(app_client):
    client, auth_db, asset_db = app_client
    asset_db.conn.execute(
        "INSERT INTO alarms (id, tag_id, device_id, severity, category, message, "
        "trigger_value, threshold, state, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("a2", "t1", "d1", "high", "process", "Over temp", 150, 100,
         "active", datetime.now(timezone.utc).isoformat()),
    )
    asset_db.conn.commit()
    token = _login(client, "operator", "operator12345!")
    resp = client.post(
        "/api/alarms/a2/acknowledge",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200


def test_unauthenticated_denied_sensors(app_client):
    client, *_ = app_client
    resp = client.get("/api/sensors/live")
    assert resp.status_code == 401


# ── Brute force protection ───────────────────────────────────────


def test_brute_force_lockout(app_client):
    client, *_ = app_client
    for _ in range(5):
        client.post("/login", json={"username": "admin", "password": "wrongpassword!"})
    resp = client.post(
        "/login",
        json={"username": "admin", "password": "admin1234567!"},
    )
    assert resp.status_code == 429


# ── Alarm state machine ─────────────────────────────────────────


def test_cleared_alarm_is_terminal():
    # auto-clear (active→cleared) is legal since the alarm suite; the
    # invariant that matters is that cleared alarms can't be revived
    a = Alarm(
        id="a1", tag_id="t1", device_id="d1",
        severity="high", category="process",
        message="test", trigger_value=1.0, threshold=2.0,
    )
    a.transition(AlarmState.cleared)
    with pytest.raises(ValueError):
        a.transition(AlarmState.acknowledged)


# ── Expired session ─────────────────────────────────────────────


def test_expired_session_returns_none(tmp_path):
    db = AuthDB(tmp_path / "auth.db", session_ttl_s=0)
    db.connect()
    user = db.create_user("testuser", "password12345", Role.viewer)
    token = db.create_session(user.id)
    import time
    time.sleep(0.1)
    assert db.validate_session(token) is None
    db.close()


# ── Password validation ─────────────────────────────────────────


def test_short_password_rejected(tmp_path):
    db = AuthDB(tmp_path / "auth.db")
    db.connect()
    with pytest.raises(ValueError, match="at least 12"):
        db.create_user("user", "short", Role.viewer)
    db.close()


# ── Backup path traversal ───────────────────────────────────────


def test_backup_label_sanitized(tmp_path):
    from runpilot.sync.daemon import BackupManager

    mgr = BackupManager(tmp_path / "backups")
    src = tmp_path / "source.db"
    src.write_bytes(b"")
    import sqlite3
    conn = sqlite3.connect(str(src))
    conn.close()
    dest = mgr.backup_sqlite(
        src, label="../../etc/evil",
    )
    assert "/" not in dest.name
    assert ".." not in dest.name
    assert dest.parent == (tmp_path / "backups")

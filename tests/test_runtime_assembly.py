"""Tests for Phase 0 runtime assembly — Recorder, LiveFeed, SSE, cookie auth."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest
from starlette.testclient import TestClient

from runpilot.api.app import create_app
from runpilot.api.live import LiveFeed
from runpilot.config.schema import Role, RunPilotConfig
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.drivers.base import Quality, TagReading
from runpilot.pipeline.recorder import Recorder
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB


def _reading(tag_id="temp-1", value=25.5):
    return TagReading(
        timestamp_utc=datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc),
        tag_id=tag_id,
        value=value,
        raw_value=value,
        quality=Quality.GOOD,
        unit="C",
        data_type="float32",
        device_id="d1",
        sequence=1,
    )


async def test_recorder_flushes_to_duckdb(tmp_path):
    ts_db = TimeSeriesDB(tmp_path / "ts.duckdb")
    ts_db.connect()
    rec = Recorder(ts_db, flush_interval_s=0.05)
    await rec.on_reading(_reading())
    await rec.start()
    await asyncio.sleep(0.15)
    await rec.stop()
    rows = ts_db.query_range(
        "temp-1",
        datetime(2025, 1, 1, tzinfo=timezone.utc),
        datetime(2025, 1, 2, tzinfo=timezone.utc),
    )
    assert len(rows) == 1
    assert rows[0]["value"] == 25.5
    ts_db.close()


async def test_recorder_final_flush_on_stop(tmp_path):
    ts_db = TimeSeriesDB(tmp_path / "ts.duckdb")
    ts_db.connect()
    rec = Recorder(ts_db, flush_interval_s=60.0)
    await rec.start()
    await rec.on_reading(_reading())
    await rec.stop()  # flush happens on stop, not the 60s timer
    rows = ts_db.query_range(
        "temp-1",
        datetime(2025, 1, 1, tzinfo=timezone.utc),
        datetime(2025, 1, 2, tzinfo=timezone.utc),
    )
    assert len(rows) == 1
    ts_db.close()


async def test_livefeed_fanout_and_drop():
    feed = LiveFeed(maxsize=2)
    q = feed.register()
    for _ in range(3):
        await feed.on_reading(_reading())
    assert q.qsize() == 2  # third dropped, no exception
    feed.unregister(q)
    await feed.on_reading(_reading())  # no registered queues — no-op


@pytest.fixture()
def app_client(tmp_path):
    from tests.test_api import _reopen_mt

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

    live = LiveFeed()
    app = create_app(config, asset_db, ts_db, auth_db, audit, live=live)
    client = TestClient(app)
    yield client, live

    asset_db.close()
    ts_db.close()
    auth_db.close()
    audit.close()


def _login(client):
    resp = client.post(
        "/login", json={"username": "admin", "password": "admin1234567!"}
    )
    return resp


def test_login_sets_cookie(app_client):
    client, _ = app_client
    resp = _login(client)
    assert resp.status_code == 200
    assert "session_token" in resp.cookies


def test_cookie_rejected_for_mutations(app_client):
    client, _ = app_client
    _login(client)  # TestClient keeps the cookie jar
    # GET with cookie works
    assert client.get("/me").status_code == 200
    # POST with cookie only (no Bearer) is rejected — CSRF containment
    assert client.post("/logout").status_code == 401


async def test_sse_generator_direct(app_client, monkeypatch):
    """Drive the SSE generator directly — TestClient.stream deadlocks on
    infinite generators (BaseHTTPMiddleware never sees the disconnect), so
    the HTTP path is covered by E2E, the generator logic here."""
    import runpilot.api.routes.sensors as sensors_mod

    monkeypatch.setattr(sensors_mod, "_HEARTBEAT_S", 0.05)
    _, live = app_client

    class FakeRequest:
        app = type("A", (), {"state": type("S", (), {"live": live})()})()
        _polls = 0

        async def is_disconnected(self):
            FakeRequest._polls += 1
            return FakeRequest._polls > 2  # a few iterations, then disconnect

    resp = await sensors_mod.live_stream(FakeRequest(), tags="temp-1")
    events = []
    async for chunk in resp.body_iterator:
        events.append(json.loads(chunk[5:]))
    assert events and all(e["type"] == "heartbeat" for e in events)
    assert live._queues == set()  # unregistered on disconnect

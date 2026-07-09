"""Tests for the workflow store, CRUD API, and runner."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from starlette.testclient import TestClient

from runpilot.api.app import create_app
from runpilot.config.schema import Role, RunPilotConfig, WorkflowConfig
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB
from runpilot.workflow.runner import WorkflowRunner
from tests.test_api import _reopen_mt
from tests.test_runtime_assembly import _reading

WF = {
    "id": "temp-monitor",
    "name": "Temperature Monitoring",
    "sources": ["d1.temp-1"],
    "transforms": [
        {"id": "avg", "type": "rolling_average", "params": {"window_size": 2}},
        {"id": "alert", "type": "threshold_check", "inputs": ["avg"],
         "params": {"hi": 20.0, "severity": "high"}},
    ],
    "destinations": ["mqtt-out"],
}

CONFIG = {
    "connectors": [{
        "id": "mqtt-out", "type": "mqtt", "mqtt": {"broker": "localhost"},
    }],
    "devices": [{
        "id": "d1", "name": "Dev", "driver": "modbus_tcp", "host": "h",
        "poll_groups": [{"name": "g", "tags": [
            {"name": "temp-1", "address": "40001", "unit": "C"},
        ]}],
    }],
    "security": {"auth_enabled": True},
}


# ── Store ───────────────────────────────────────────────────────────

def test_workflow_store_roundtrip(tmp_path):
    db = AssetDB(tmp_path / "a.db")
    db.connect()
    cfg = WorkflowConfig.model_validate(WF)
    db.save_workflow(cfg, {"avg": {"x": 10, "y": 20}})
    got_cfg, got_ui = db.get_workflow("temp-monitor")
    assert got_cfg == cfg
    assert got_ui == {"avg": {"x": 10, "y": 20}}
    cfg.enabled = False
    db.save_workflow(cfg)  # upsert
    assert len(db.list_workflows()) == 1
    assert db.list_workflows()[0][0].enabled is False
    assert db.delete_workflow("temp-monitor") is True
    assert db.get_workflow("temp-monitor") is None
    db.close()


# ── CRUD API ────────────────────────────────────────────────────────

@pytest.fixture()
def wf_client(tmp_path):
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
    auth_db.create_user("viewer", "viewer1234567!", Role.viewer)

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


def test_transforms_endpoint(wf_client):
    client, *_ = wf_client
    resp = client.get("/api/workflows/transforms", headers=_auth(client))
    assert resp.status_code == 200
    transforms = {t["type"]: t for t in resp.json()["transforms"]}
    assert len(transforms) == 16
    assert any(p["name"] == "hi" for p in transforms["threshold_check"]["params"])


def test_put_get_roundtrip_and_audit(wf_client):
    client, _, audit = wf_client
    h = _auth(client)
    resp = client.put(
        "/api/workflows/temp-monitor",
        json={"config": WF, "ui": {"avg": {"x": 1, "y": 2}}},
        headers=h,
    )
    assert resp.status_code == 200
    assert resp.json()["deployed"] is False  # no runner in test app
    got = client.get("/api/workflows/temp-monitor", headers=h).json()
    assert got["config"]["id"] == "temp-monitor"
    assert got["ui"] == {"avg": {"x": 1, "y": 2}}
    assert any(e.action == "workflow_save" for e in audit.query())


def test_put_validation_errors(wf_client):
    client, *_ = wf_client
    h = _auth(client)
    # 422: not a valid WorkflowConfig
    assert client.put(
        "/api/workflows/x", json={"config": {"id": "x"}}, headers=h
    ).status_code == 422
    # 400: id mismatch
    assert client.put(
        "/api/workflows/other", json={"config": WF}, headers=h
    ).status_code == 400
    # 400: unknown transform type (the old threshold_alert bug, now rejected)
    bad = {**WF, "transforms": [{"id": "a", "type": "threshold_alert"}]}
    resp = client.put("/api/workflows/temp-monitor",
                      json={"config": bad}, headers=h)
    assert resp.status_code == 400 and "threshold_alert" in resp.json()["detail"]
    # 400: cycle
    cyclic = {**WF, "transforms": [
        {"id": "a", "type": "rename", "inputs": ["b"]},
        {"id": "b", "type": "rename", "inputs": ["a"]},
    ]}
    assert client.put("/api/workflows/temp-monitor",
                      json={"config": cyclic}, headers=h).status_code == 400
    # 400: unknown destination
    bad_dest = {**WF, "destinations": ["nope"]}
    assert client.put("/api/workflows/temp-monitor",
                      json={"config": bad_dest}, headers=h).status_code == 400
    # 400: input references unknown transform id
    bad_input = {**WF, "transforms": [
        {"id": "a", "type": "rename", "inputs": ["ghost"]},
    ]}
    assert client.put("/api/workflows/temp-monitor",
                      json={"config": bad_input}, headers=h).status_code == 400


def test_rbac_viewer_reads_but_cannot_write(wf_client):
    client, *_ = wf_client
    hv = _auth(client, "viewer", "viewer1234567!")
    assert client.get("/api/workflows", headers=hv).status_code == 200
    assert client.put(
        "/api/workflows/temp-monitor", json={"config": WF}, headers=hv
    ).status_code == 403
    assert client.delete(
        "/api/workflows/temp-monitor", headers=hv
    ).status_code == 403


def test_enable_disable_delete(wf_client):
    client, *_ = wf_client
    h = _auth(client)
    client.put("/api/workflows/temp-monitor", json={"config": WF}, headers=h)
    resp = client.post("/api/workflows/temp-monitor/disable", headers=h)
    assert resp.json()["config"]["enabled"] is False
    resp = client.post("/api/workflows/temp-monitor/enable", headers=h)
    assert resp.json()["config"]["enabled"] is True
    assert client.delete(
        "/api/workflows/temp-monitor", headers=h
    ).json()["detail"] == "deleted"
    assert client.get(
        "/api/workflows/temp-monitor", headers=h
    ).status_code == 404


def test_palette(wf_client):
    client, *_ = wf_client
    data = client.get("/api/palette", headers=_auth(client)).json()
    assert data["devices"][0]["tags"][0]["name"] == "temp-1"
    assert data["connectors"][0]["id"] == "mqtt-out"


# ── Runner ──────────────────────────────────────────────────────────

class FakeBus:
    """Captures subscriptions; tests invoke callbacks directly."""

    def __init__(self):
        self.subs: dict[str, object] = {}

    def subject(self, stage, device_id, tag_id):
        return f"{stage}.{device_id}.{tag_id}"

    async def subscribe(self, subject, callback):
        self.subs[subject] = callback
        sub = AsyncMock()
        return sub


@pytest.fixture()
def runner_env(tmp_path):
    db = AssetDB(tmp_path / "a.db")
    db.connect()
    bus = FakeBus()
    mqtt = AsyncMock()
    runner = WorkflowRunner(bus, db, {"mqtt-out": mqtt}, batch_window_s=0.05)
    yield runner, bus, db, mqtt
    db.close()


async def test_runner_end_to_end(runner_env):
    import asyncio

    runner, bus, db, mqtt = runner_env
    await runner.start(seed=[WorkflowConfig.model_validate(WF)])
    assert "enriched.d1.temp-1" in bus.subs

    cb = bus.subs["enriched.d1.temp-1"]
    await cb(_reading(value=30.0))  # above hi=20 → alarm
    await cb(_reading(value=35.0))  # different value/message — still deduped
    await asyncio.sleep(0.15)

    status = runner.status("temp-monitor")
    assert status["running"] is True
    assert status["readings_in"] == 2
    assert status["readings_out"] > 0
    assert status["alarms_raised"] == 1  # dedupe: one active alarm per tag

    mqtt.push.assert_awaited()
    rows = db.conn.execute(
        "SELECT * FROM alarms WHERE state = 'active'"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["severity"] == "high"
    await runner.stop()


async def test_runner_skips_disabled(runner_env):
    import asyncio

    runner, bus, db, mqtt = runner_env
    cfg = WorkflowConfig.model_validate({**WF, "enabled": False})
    await runner.start(seed=[cfg])
    assert bus.subs == {}  # no subscription at all
    assert runner.status("temp-monitor") == {"running": False}
    await asyncio.sleep(0.1)
    mqtt.push.assert_not_awaited()
    await runner.stop()


async def test_engine_seeds_state_transforms_still_work():
    """Regression: the engine pre-seeds _state with a plain dict —
    rolling_average must not index it like a defaultdict (crashed in E2E,
    masked by skip_and_log passthrough)."""
    from runpilot.workflow.engine import WorkflowEngine

    cfg = WorkflowConfig.model_validate(
        {**WF, "error_policy": "stop_workflow"}  # crashes must surface
    )
    engine = WorkflowEngine(cfg)
    await engine.execute([{"tag_id": "t", "value": 30.0, "timestamp": 1.0}])
    out = await engine.execute([{"tag_id": "t", "value": 40.0, "timestamp": 2.0}])
    assert out[0]["value"] == 35.0  # (30+40)/2 — proves averaging really ran
    assert "alarm" in out[0]


async def test_runner_reload_picks_up_changes(runner_env):
    runner, bus, db, mqtt = runner_env
    await runner.start(seed=[WorkflowConfig.model_validate(WF)])
    cfg, ui = db.get_workflow("temp-monitor")
    cfg.enabled = False
    db.save_workflow(cfg, ui)
    await runner.reload("temp-monitor")
    assert runner.status("temp-monitor") == {"running": False}
    await runner.stop()


async def test_anomaly_alarm_category_queryable_feed(tmp_path):
    """anomaly_detect alarms persist with category='anomaly' and are
    queryable via GET /api/alarms?category=anomaly (not ?category=process)."""
    import asyncio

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

    bus = FakeBus()
    runner = WorkflowRunner(
        bus, asset_db, {"mqtt-out": AsyncMock()}, batch_window_s=0.05
    )
    wf = {**WF, "transforms": [
        {"id": "anom", "type": "anomaly_detect",
         "params": {"zscore_threshold": 3.0}},
    ]}
    await runner.start(seed=[WorkflowConfig.model_validate(wf)])
    cb = bus.subs["enriched.d1.temp-1"]
    for v in (10.0, 10.5, 10.2, 10.4, 10.1):  # stable baseline
        await cb(_reading(value=v))
    await cb(_reading(value=50.0))  # spike → z-score anomaly
    await asyncio.sleep(0.2)
    await runner.stop()

    rows = asset_db.conn.execute(
        "SELECT * FROM alarms WHERE state = 'active'"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["category"] == "anomaly"

    app = create_app(config, asset_db, ts_db, auth_db, audit)
    client = TestClient(app)
    h = _auth(client)
    feed = client.get("/api/alarms", params={"category": "anomaly"},
                      headers=h).json()
    assert len(feed) == 1
    assert feed[0]["category"] == "anomaly"
    assert feed[0]["tag_id"] == "temp-1"
    assert client.get("/api/alarms", params={"category": "process"},
                      headers=h).json() == []
    for db in (asset_db, ts_db, auth_db, audit):
        db.close()


# ── orchestration deploy validation ─────────────────────────────────

SUB = {
    "id": "sub-wf", "name": "Sub", "sources": [],
    "transforms": [{"id": "avg", "type": "rolling_average",
                    "params": {"window_size": 2}}],
    "destinations": [],
}


def _deploy(client, wf_id, cfg):
    return client.put(f"/api/workflows/{wf_id}",
                      json={"config": cfg}, headers=_auth(client))


def test_orchestration_deploy_and_guards(wf_client):
    client, *_ = wf_client
    assert _deploy(client, "sub-wf", SUB).status_code == 200

    parent = {"id": "parent-wf", "name": "Parent", "sources": ["d1.temp-1"],
              "transforms": [{"id": "call", "type": "run_workflow",
                              "params": {"workflow": "sub-wf"}}],
              "destinations": []}
    assert _deploy(client, "parent-wf", parent).status_code == 200

    # unknown ref
    bad = {**parent, "transforms": [{"id": "call", "type": "run_workflow",
                                     "params": {"workflow": "ghost"}}]}
    r = _deploy(client, "parent-wf", bad)
    assert r.status_code == 400 and "unknown workflow" in r.json()["detail"]

    # empty ref
    empty = {**parent, "transforms": [{"id": "call", "type": "run_workflow",
                                       "params": {}}]}
    r = _deploy(client, "parent-wf", empty)
    assert r.status_code == 400 and "select a workflow" in r.json()["detail"]

    # self reference
    selfref = {"id": "loop-wf", "name": "Loop", "sources": ["d1.temp-1"],
               "transforms": [{"id": "c", "type": "run_workflow",
                               "params": {"workflow": "loop-wf"}}],
               "destinations": []}
    r = _deploy(client, "loop-wf", selfref)
    assert r.status_code == 400 and "own workflow" in r.json()["detail"]


def test_orchestration_cycle_rejected(wf_client):
    client, *_ = wf_client
    _deploy(client, "sub-wf", SUB)
    parent = {"id": "parent-wf", "name": "Parent", "sources": ["d1.temp-1"],
              "transforms": [{"id": "call", "type": "run_workflow",
                              "params": {"workflow": "sub-wf"}}],
              "destinations": []}
    assert _deploy(client, "parent-wf", parent).status_code == 200
    # now make sub invoke parent → cycle
    cyclic = {**SUB, "transforms": [{"id": "c", "type": "run_workflow",
                                     "params": {"workflow": "parent-wf"}}]}
    r = _deploy(client, "sub-wf", cyclic)
    assert r.status_code == 400 and "cycle" in r.json()["detail"]

"""Tests for alarm operations: auto-clear, flood cap, shelving, escalation."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from runpilot.alarms import AlarmOps
from runpilot.api.app import create_app
from runpilot.config.schema import Role, RunPilotConfig, WorkflowConfig
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.models.alarm import Alarm, AlarmState
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB
from tests.test_api import _reopen_mt


def _insert_alarm(db, tag_id="t1", severity="high", state="active",
                  created_at=None, acknowledged_at=None):
    aid = uuid.uuid4().hex[:10]
    db.conn.execute(
        "INSERT INTO alarms (id, tag_id, device_id, severity, category, "
        "message, state, created_at, acknowledged_at) "
        "VALUES (?, ?, 'd1', ?, 'process', 'm', ?, ?, ?)",
        (aid, tag_id, severity, state,
         (created_at or datetime.now(timezone.utc)).isoformat(),
         acknowledged_at),
    )
    db.conn.commit()
    return aid


def _state(db, aid):
    return db.conn.execute(
        "SELECT * FROM alarms WHERE id = ?", (aid,)
    ).fetchone()


# ── model transition legality ───────────────────────────────────────

def test_active_to_cleared_now_legal():
    a = Alarm(id="x", tag_id="t", device_id="d", severity="high",
              category="process", message="m", trigger_value=1.0,
              threshold=0.5)
    a.transition(AlarmState.cleared)
    assert a.state == AlarmState.cleared and a.cleared_at is not None
    with pytest.raises(ValueError):
        a.transition(AlarmState.acknowledged)  # cleared is terminal


# ── runner auto-clear + flood cap (no bus needed) ──────────────────

@pytest.fixture()
def runner_slot(tmp_path):
    from runpilot.workflow.engine import WorkflowEngine
    from runpilot.workflow.runner import WorkflowRunner, _Slot

    db = AssetDB(tmp_path / "a.db")
    db.connect()
    cfg = RunPilotConfig.model_validate(
        {"alarms": {"auto_clear_batches": 3, "flood_rate_cap_per_min": 2}}
    )
    runner = WorkflowRunner(bus=None, asset_db=db, connectors={}, config=cfg)
    wf = WorkflowConfig(id="w", name="w", sources=[], transforms=[])
    slot = _Slot(engine=WorkflowEngine(wf))
    yield runner, slot, wf, db
    db.close()


def _reading(tag, alarm=None):
    r = {"tag_id": tag, "device_id": "d1", "value": 1.0}
    if alarm:
        r["alarm"] = alarm
    return r


def test_auto_clear_after_streak(runner_slot):
    runner, slot, wf, db = runner_slot
    runner._persist_alarms(wf, slot, [_reading("t1", {"severity": "high",
                                                      "message": "hot"})])
    aid = db.conn.execute("SELECT id FROM alarms").fetchone()["id"]
    # two in-range batches: not yet cleared (threshold 3)
    for _ in range(2):
        runner._persist_alarms(wf, slot, [_reading("t1")])
    assert _state(db, aid)["state"] == "active"
    runner._persist_alarms(wf, slot, [_reading("t1")])  # third → cleared
    row = _state(db, aid)
    assert row["state"] == "cleared" and row["cleared_at"] is not None


def test_flap_resets_streak(runner_slot):
    runner, slot, wf, db = runner_slot
    alarm = {"severity": "high", "message": "hot"}
    runner._persist_alarms(wf, slot, [_reading("t1", alarm)])
    aid = db.conn.execute("SELECT id FROM alarms").fetchone()["id"]
    runner._persist_alarms(wf, slot, [_reading("t1")])
    runner._persist_alarms(wf, slot, [_reading("t1")])
    runner._persist_alarms(wf, slot, [_reading("t1", alarm)])  # flap
    runner._persist_alarms(wf, slot, [_reading("t1")])
    runner._persist_alarms(wf, slot, [_reading("t1")])
    assert _state(db, aid)["state"] == "active"  # streak never hit 3


def test_flood_cap(runner_slot):
    runner, slot, wf, db = runner_slot
    alarm = {"severity": "high", "message": "hot"}
    for i in range(5):
        # clear the dedupe by clearing the alarm each round so only the
        # rate cap constrains raises
        runner._persist_alarms(wf, slot, [_reading("t1", alarm)])
        db.conn.execute("UPDATE alarms SET state = 'cleared'")
        db.conn.commit()
    raised = db.conn.execute("SELECT COUNT(*) FROM alarms").fetchone()[0]
    assert raised == 2  # cap 2/min
    assert slot.status["alarms_suppressed"] == 3


# ── escalation ──────────────────────────────────────────────────────

class _StubMgr:
    def __init__(self):
        self.pushed = []

    async def push(self, batch):
        self.pushed.extend(batch)


async def test_escalation_tick(tmp_path):
    db = AssetDB(tmp_path / "a.db")
    db.connect()
    audit = AuditLog(tmp_path / "audit.db")
    audit.connect()
    cfg = RunPilotConfig.model_validate({"alarms": {"escalation": {
        "after_min": 15, "severities": ["high"], "bump_to": "critical",
        "notify_connector": "mq",
    }}})
    now = datetime.now(timezone.utc)
    mgr = _StubMgr()
    ops = AlarmOps(db, cfg, connectors={"mq": mgr}, audit=audit,
                   now_fn=lambda: now)

    old = _insert_alarm(db, "t-old", created_at=now - timedelta(minutes=20))
    fresh = _insert_alarm(db, "t-new", created_at=now - timedelta(minutes=5))
    acked = _insert_alarm(db, "t-ack",
                          created_at=now - timedelta(minutes=30),
                          acknowledged_at=now.isoformat())
    shelved = _insert_alarm(db, "t-shelf",
                            created_at=now - timedelta(minutes=30))
    db.conn.execute(
        "UPDATE alarms SET shelved_until = ? WHERE id = ?",
        ((now + timedelta(hours=1)).isoformat(), shelved),
    )
    db.conn.commit()

    assert await ops.tick() == 1  # only the old, unacked, unshelved one
    row = _state(db, old)
    assert row["severity"] == "critical" and row["escalated_at"]
    assert _state(db, fresh)["severity"] == "high"
    assert _state(db, acked)["escalated_at"] is None
    assert _state(db, shelved)["escalated_at"] is None
    assert mgr.pushed[0]["type"] == "alarm_escalated"
    assert any(e.action == "alarm_escalated" for e in audit.query())
    assert await ops.tick() == 0  # idempotent — already escalated
    db.close()
    audit.close()


async def test_escalation_disabled_without_policy(tmp_path):
    db = AssetDB(tmp_path / "a.db")
    db.connect()
    ops = AlarmOps(db, RunPilotConfig.model_validate({}))
    _insert_alarm(db, created_at=datetime.now(timezone.utc)
                  - timedelta(hours=2))
    assert await ops.tick() == 0
    db.close()


# ── shelve API ──────────────────────────────────────────────────────

@pytest.fixture()
def alarm_client(tmp_path):
    config = RunPilotConfig.model_validate({"security": {"auth_enabled": True}})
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
    auth_db.create_user("op", "operator12345!", Role.operator)
    auth_db.create_user("view", "viewer1234567!", Role.viewer)
    app = create_app(config, asset_db, ts_db, auth_db, audit)
    client = TestClient(app)
    yield client, asset_db
    for d in (asset_db, ts_db, auth_db, audit):
        d.close()


def _auth(client, user, pw):
    token = client.post(
        "/login", json={"username": user, "password": pw}
    ).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_shelve_suppresses_from_default_list(alarm_client):
    client, db = alarm_client
    aid = _insert_alarm(db)
    h = _auth(client, "op", "operator12345!")
    # viewer can't shelve
    hv = _auth(client, "view", "viewer1234567!")
    assert client.post(f"/api/alarms/{aid}/shelve", json={"minutes": 30},
                       headers=hv).status_code == 403
    resp = client.post(f"/api/alarms/{aid}/shelve", json={"minutes": 30},
                       headers=h)
    assert resp.status_code == 200
    # default list hides it; include_shelved shows it flagged
    assert client.get("/api/alarms?state=active", headers=h).json() == []
    rows = client.get("/api/alarms?state=active&include_shelved=true",
                      headers=h).json()
    assert rows[0]["shelved"] is True
    # bounds
    assert client.post(f"/api/alarms/{aid}/shelve", json={"minutes": 9999},
                       headers=h).status_code == 400
    assert client.post("/api/alarms/ghost/shelve", json={"minutes": 30},
                       headers=h).status_code == 404

"""Tests for operator andon (downtime) + shift-handover/daily reports."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from runpilot.ai.llm.provider import LLMService
from runpilot.api.app import create_app
from runpilot.config.schema import AIConfig, Role, RunPilotConfig
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB
from tests.test_api import _reopen_mt


class FakeGenLLM(LLMService):
    """Canned generate() output; captures the prompt it was given.

    Overrides _call_endpoint (used by LLMService.generate) — FakeChatLLM
    in test_agent.py only fakes the chat/tool path.
    """

    def __init__(self, response: str = "FAKE HANDOVER") -> None:
        super().__init__(AIConfig.model_validate({}))
        self.response = response
        self.prompts: list[str] = []

    async def _call_endpoint(self, ep, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.response


@pytest.fixture()
def rig(tmp_path):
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

    now = datetime.now(timezone.utc)
    conn = asset_db.conn
    conn.execute(
        "INSERT INTO shifts (id, name, start_time, end_time) "
        "VALUES (?, ?, ?, ?)",
        ("shift-a", "Day", (now - timedelta(hours=2)).isoformat(),
         (now + timedelta(hours=6)).isoformat()),
    )
    conn.execute(
        "INSERT INTO production_runs (id, line_id, product, start_time, "
        "end_time, target_count, good_count, reject_count, "
        "planned_downtime_s, unplanned_downtime_s) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("run-1", "line-1", "widget", (now - timedelta(hours=1)).isoformat(),
         None, 500, 412, 7, 600, 300),
    )
    conn.execute(
        "INSERT INTO downtime_events (id, equipment_id, start_time, "
        "end_time, category, subcategory, reason, shift_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("dt-seeded000001", "press-1",
         (now - timedelta(minutes=30)).isoformat(),
         (now - timedelta(minutes=10)).isoformat(),
         "unplanned", "jam", "material jam", "shift-a"),
    )
    for i, sev in enumerate(("critical", "warning")):
        conn.execute(
            "INSERT INTO alarms (id, tag_id, device_id, severity, category, "
            "message, state, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (f"al-{i}", "temp", "d1", sev, "process", f"{sev} alarm",
             "active", (now - timedelta(minutes=20)).isoformat()),
        )
    conn.commit()

    app = create_app(config, asset_db, ts_db, auth_db, audit)
    client = TestClient(app)
    yield client, asset_db, audit, now
    for db in (asset_db, ts_db, auth_db, audit):
        db.close()


def _auth(client, user="op", pw="operator12345!"):
    token = client.post(
        "/login", json={"username": user, "password": pw}
    ).json()["token"]
    return {"Authorization": f"Bearer {token}"}


# ── Andon ───────────────────────────────────────────────────────────


def test_downtime_start_resolves_shift_and_audits(rig):
    client, _, audit, _ = rig
    h = _auth(client)
    resp = client.post("/api/downtime", json={
        "equipment_id": "press-1", "category": "unplanned",
        "reason": "belt snapped",
    }, headers=h)
    assert resp.status_code == 200
    row = resp.json()
    assert row["id"].startswith("dt-")
    assert row["shift_id"] == "shift-a"
    assert row["end_time"] is None
    assert any(e.action == "downtime_start" for e in audit.query())
    # bad category rejected by the DowntimeEvent model
    assert client.post("/api/downtime", json={
        "equipment_id": "press-1", "category": "oops", "reason": "x",
    }, headers=h).status_code == 400
    # missing equipment_id
    assert client.post("/api/downtime", json={
        "category": "planned", "reason": "x",
    }, headers=h).status_code == 400


def test_downtime_rbac(rig):
    client, *_ = rig
    hv = _auth(client, "view", "viewer1234567!")
    assert client.post("/api/downtime", json={
        "equipment_id": "press-1", "category": "planned", "reason": "pm",
    }, headers=hv).status_code == 403
    # viewer can still read the log
    assert client.get("/api/downtime", headers=hv).status_code == 200


def test_downtime_end_and_double_end(rig):
    client, _, audit, _ = rig
    h = _auth(client)
    dt = client.post("/api/downtime", json={
        "equipment_id": "cnc-2", "category": "planned",
        "reason": "changeover",
    }, headers=h).json()
    resp = client.post(f"/api/downtime/{dt['id']}/end", headers=h)
    assert resp.status_code == 200
    assert resp.json()["end_time"]
    assert client.post(
        f"/api/downtime/{dt['id']}/end", headers=h
    ).status_code == 400
    assert client.post(
        "/api/downtime/dt-nope/end", headers=h
    ).status_code == 404
    assert any(e.action == "downtime_end" for e in audit.query())


def test_downtime_list_filters(rig):
    client, _, _, now = rig
    h = _auth(client)
    rows = client.get(
        "/api/downtime?equipment_id=press-1", headers=h
    ).json()
    assert [r["equipment_id"] for r in rows] == ["press-1"]
    future = (now + timedelta(hours=1)).isoformat()
    assert client.get(
        "/api/downtime", params={"since": future}, headers=h
    ).json() == []
    assert client.get(
        "/api/downtime?since=garbage", headers=h
    ).status_code == 400


# ── Reports ─────────────────────────────────────────────────────────


def test_shift_handover_with_llm(rig):
    client, *_ = rig
    fake = FakeGenLLM("## Handover\nAll systems nominal-ish.")
    client.app.state.llm = fake
    resp = client.get("/api/reports/shift-handover", headers=_auth(client))
    assert resp.status_code == 200
    body = resp.json()
    assert "All systems nominal-ish" in body["markdown"]
    data = body["data"]
    assert data["shift"]["id"] == "shift-a"
    assert data["alarms"]["total"] == 2
    assert data["alarms"]["by_severity"] == {"critical": 1, "warning": 1}
    assert data["production"]["good_count"] == 412
    assert data["production"]["reject_count"] == 7
    assert len(data["downtime"]) == 1
    # the prompt handed to the LLM carried the real numbers
    prompt = fake.prompts[0]
    assert "412" in prompt and "critical" in prompt and "material jam" in prompt


def test_shift_handover_without_llm(rig):
    client, *_ = rig
    client.app.state.llm = None
    resp = client.get("/api/reports/shift-handover", headers=_auth(client))
    assert resp.status_code == 200
    md = resp.json()["markdown"]
    assert "Total: 2" in md
    assert "critical: 1" in md
    assert "press-1" in md


def test_daily_report(rig):
    client, _, _, now = rig
    client.app.state.llm = None
    h = _auth(client)
    day = (now - timedelta(minutes=20)).date().isoformat()
    resp = client.get(f"/api/reports/daily?date={day}", headers=h)
    assert resp.status_code == 200
    body = resp.json()
    assert body["data"]["alarms"]["total"] == 2
    assert "energy" in body["data"]
    assert day in body["markdown"]
    # default date is today; garbage date is rejected
    assert client.get("/api/reports/daily", headers=h).status_code == 200
    assert client.get(
        "/api/reports/daily?date=not-a-date", headers=h
    ).status_code == 400

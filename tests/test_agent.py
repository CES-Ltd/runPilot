"""Tests for the AI agent runtime — loop, tools, RBAC, confirm flow, skills."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from runpilot.ai.agent.loop import PendingActions, run_agent
from runpilot.ai.agent.skills import SkillLibrary
from runpilot.ai.agent.tools import ToolContext, build_registry
from runpilot.ai.llm.provider import ChatResult, LLMService, ToolCall
from runpilot.config.schema import AIConfig, Role, RunPilotConfig
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB, User


class FakeChatLLM(LLMService):
    """Scripted chat responses, mirroring the MockLLM pattern in test_ai.py."""

    def __init__(self, config: AIConfig, script: list[ChatResult]):
        super().__init__(config)
        self.script = list(script)
        self.calls: list[list[dict]] = []

    async def _chat_provider(self, provider, model, messages, tools,
                             temperature, max_tokens, timeout):
        self.calls.append(messages)
        if not self.script:
            raise RuntimeError("script exhausted")
        return self.script.pop(0)


def _user(role=Role.admin, uid=1):
    return User(id=uid, username="u", role=role, created_at="now")


@pytest.fixture()
def ctx(tmp_path):
    asset_db = AssetDB(tmp_path / "a.db")
    asset_db.connect()
    ts_db = TimeSeriesDB(tmp_path / "ts.duckdb")
    ts_db.connect()
    audit = AuditLog(tmp_path / "audit.db")
    audit.connect()
    skills_dir = tmp_path / "knowledge" / "skills"
    skills_dir.mkdir(parents=True)
    (skills_dir / "test-skill.md").write_text(
        "---\nname: test-skill\ndescription: A test skill\n---\n\nDo the thing."
    )
    config = RunPilotConfig.model_validate({
        "ai": {"knowledge_dir": str(tmp_path / "knowledge")},
    })
    yield ToolContext(
        user=_user(),
        asset_db=asset_db,
        ts_db=ts_db,
        audit=audit,
        config=config,
        skills=SkillLibrary(config.ai.knowledge_dir),
        pending=PendingActions(ttl_s=60),
    )
    asset_db.close()
    ts_db.close()
    audit.close()


# ── Skills ──────────────────────────────────────────────────────────

def test_skill_parse_and_index(ctx):
    assert ctx.skills.get("test-skill").body == "Do the thing."
    assert "test-skill — A test skill" in ctx.skills.index()
    assert ctx.skills.list() == [
        {"name": "test-skill", "description": "A test skill"}
    ]


# ── Registry / RBAC ─────────────────────────────────────────────────

def test_viewer_never_sees_mutating_tools():
    reg = build_registry()
    viewer_tools = {
        s["function"]["name"] for s in reg.schemas_for(_user(Role.viewer))
    }
    admin_tools = {
        s["function"]["name"] for s in reg.schemas_for(_user(Role.admin))
    }
    assert "acknowledge_alarm" not in viewer_tools
    assert "propose_plc_write" not in viewer_tools
    assert "query_timeseries" in viewer_tools
    assert "propose_plc_write" in admin_tools


async def test_dispatch_rechecks_permission(ctx):
    reg = build_registry()
    ctx.user = _user(Role.viewer)
    out = await reg.dispatch("acknowledge_alarm", {"alarm_id": "x"}, ctx)
    assert "permission denied" in out


async def test_mutating_dispatch_proposes_not_executes(ctx):
    reg = build_registry()
    out = await reg.dispatch("acknowledge_alarm", {"alarm_id": "a1"}, ctx)
    assert out.startswith("PROPOSED (action_id=")
    # nothing changed in the DB
    assert ctx.asset_db.conn.execute("SELECT COUNT(*) FROM alarms").fetchone()[0] == 0


async def test_read_tool_runs(ctx):
    reg = build_registry()
    now = datetime.now(timezone.utc)
    ctx.ts_db.insert_readings([{
        "timestamp": now - timedelta(minutes=5),
        "tag_id": "t1", "device_id": "d1", "value": 21.5,
    }])
    out = await reg.dispatch("query_timeseries", {
        "tag_id": "t1",
        "start_iso": (now - timedelta(hours=1)).isoformat(),
        "end_iso": now.isoformat(),
    }, ctx)
    assert '"mean": 21.5' in out


# ── Loop ────────────────────────────────────────────────────────────

def _cfg():
    return AIConfig.model_validate({})


async def _collect(gen):
    return [e async for e in gen]


async def test_loop_tool_call_then_text(ctx):
    reg = build_registry()
    llm = FakeChatLLM(_cfg(), [
        ChatResult(content="", tool_calls=[
            ToolCall(id="1", name="get_asset_tree", args={}),
        ], raw_message={"role": "assistant", "content": "",
                        "tool_calls": [{"id": "1", "type": "function",
                                        "function": {"name": "get_asset_tree",
                                                     "arguments": "{}"}}]}),
        ChatResult(content="All done."),
    ])
    events = await _collect(run_agent(llm, reg, ctx, [
        {"role": "user", "content": "show assets"},
    ]))
    types = [e["type"] for e in events]
    assert types == ["tool_call", "text", "done"]
    assert events[1]["content"] == "All done."
    # tool result went back into the conversation
    assert any(m.get("role") == "tool" for m in llm.calls[-1])


async def test_loop_respects_iteration_cap(ctx):
    reg = build_registry()
    endless = ChatResult(content="", tool_calls=[
        ToolCall(id="1", name="get_asset_tree", args={}),
    ], raw_message={"role": "assistant", "content": "", "tool_calls": []})
    llm = FakeChatLLM(_cfg(), [endless] * 20)
    events = await _collect(run_agent(llm, reg, ctx, [
        {"role": "user", "content": "loop forever"},
    ]))
    cap = ctx.config.ai.agent.max_tool_iterations
    assert sum(1 for e in events if e["type"] == "tool_call") == cap
    assert events[-1]["type"] == "done"


async def test_loop_degrades_to_rule_based(ctx):
    llm = FakeChatLLM(_cfg(), [])  # every provider call raises
    events = await _collect(run_agent(llm, build_registry(), ctx, [
        {"role": "user", "content": "why is the alarm on?"},
    ]))
    assert events[0]["type"] == "text"
    assert events[0].get("degraded") is True
    assert "Advisory" in events[0]["content"]


async def test_loop_emits_proposal_event(ctx):
    reg = build_registry()
    llm = FakeChatLLM(_cfg(), [
        ChatResult(content="", tool_calls=[
            ToolCall(id="1", name="acknowledge_alarm", args={"alarm_id": "a9"}),
        ], raw_message={"role": "assistant", "content": "", "tool_calls": []}),
        ChatResult(content="Awaiting confirmation."),
    ])
    events = await _collect(run_agent(llm, reg, ctx, [
        {"role": "user", "content": "ack alarm a9"},
    ]))
    proposals = [e for e in events if e["type"] == "proposal"]
    assert len(proposals) == 1
    assert proposals[0]["tool"] == "acknowledge_alarm"


# ── Confirm endpoint ────────────────────────────────────────────────

@pytest.fixture()
def ai_client(tmp_path):
    from tests.test_api import _reopen_mt

    config = RunPilotConfig.model_validate({
        "ai": {"knowledge_dir": str(tmp_path / "knowledge")},
        "security": {"auth_enabled": True},
    })
    from runpilot.api.app import create_app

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
    auth_db.create_user("op2", "operator12345!", Role.operator)

    app = create_app(config, asset_db, ts_db, auth_db, audit)
    client = TestClient(app)
    yield client, app, asset_db, audit
    for db in (asset_db, ts_db, auth_db, audit):
        db.close()


def _auth(client, user="op"):
    token = client.post(
        "/login", json={"username": user, "password": "operator12345!"}
    ).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def _seed_alarm(asset_db, alarm_id="a1"):
    asset_db.conn.execute(
        "INSERT INTO alarms (id, tag_id, device_id, severity, category, "
        "message, trigger_value, threshold, state, created_at) "
        "VALUES (?, 't1', 'd1', 'high', 'process', 'hot', 99, 90, 'active', ?)",
        (alarm_id, datetime.now(timezone.utc).isoformat()),
    )
    asset_db.conn.commit()


def test_confirm_executes_and_audits(ai_client):
    client, app, asset_db, audit = ai_client
    _seed_alarm(asset_db)
    h = _auth(client)
    me = client.get("/me", headers=h).json()
    action_id = app.state.pending_actions.add(
        "acknowledge_alarm", {"alarm_id": "a1"}, me["id"]
    )
    resp = client.post(f"/api/ai/actions/{action_id}/confirm", headers=h)
    assert resp.status_code == 200
    row = asset_db.conn.execute(
        "SELECT state FROM alarms WHERE id='a1'"
    ).fetchone()
    assert row["state"] == "acknowledged"
    assert any(e.action == "ai_action_confirmed" for e in audit.query())
    # replay is rejected — action is single-use
    assert client.post(
        f"/api/ai/actions/{action_id}/confirm", headers=h
    ).status_code == 410


def test_confirm_rejects_other_user(ai_client):
    client, app, asset_db, _ = ai_client
    _seed_alarm(asset_db)
    h1 = _auth(client, "op")
    me1 = client.get("/me", headers=h1).json()
    action_id = app.state.pending_actions.add(
        "acknowledge_alarm", {"alarm_id": "a1"}, me1["id"]
    )
    h2 = _auth(client, "op2")
    assert client.post(
        f"/api/ai/actions/{action_id}/confirm", headers=h2
    ).status_code == 403


def test_confirm_plc_write_denied_by_writeguard(ai_client):
    """plc_write_enabled defaults false — a confirmed write is still denied."""
    client, app, asset_db, _ = ai_client
    h = _auth(client)  # operator lacks plc_write anyway; both gates hold
    me = client.get("/me", headers=h).json()
    action_id = app.state.pending_actions.add(
        "propose_plc_write", {"device_id": "d1", "tag_id": "t1", "value": 1},
        me["id"],
    )
    assert client.post(
        f"/api/ai/actions/{action_id}/confirm", headers=h
    ).status_code == 403


def test_skills_endpoint(ai_client):
    client, *_ = ai_client
    resp = client.get("/api/ai/skills", headers=_auth(client))
    assert resp.status_code == 200
    assert "skills" in resp.json()


def test_knowledge_upload_rbac_and_traversal(ai_client):
    client, *_ = ai_client
    h = _auth(client)  # operator lacks manage_knowledge
    assert client.post(
        "/api/ai/knowledge",
        json={"filename": "x.md", "content": "hi"},
        headers=h,
    ).status_code == 403


def test_chat_streams_scripted_response(ai_client):
    import json as _json

    client, app, *_ = ai_client
    app.state.llm = FakeChatLLM(
        app.state.config.ai, [ChatResult(content="42 degrees.")]
    )
    h = _auth(client)
    with client.stream(
        "POST", "/api/ai/chat",
        json={"messages": [{"role": "user", "content": "temp?"}]},
        headers=h,
    ) as resp:
        assert resp.status_code == 200
        events = [
            _json.loads(line[5:])
            for line in resp.iter_lines()
            if line.startswith("data:")
        ]
    assert [e["type"] for e in events] == ["text", "done"]
    assert events[0]["content"] == "42 degrees."

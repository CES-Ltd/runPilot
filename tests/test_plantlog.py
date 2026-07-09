"""Tests for the plant-log forum/tickets + search_plant_log tool +
the agent's answer-at-limit behavior + knowledge delete."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from runpilot.api.app import create_app
from runpilot.config.schema import Role, RunPilotConfig
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.models.asset import Asset
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB
from tests.test_api import _reopen_mt


@pytest.fixture()
def log_client(tmp_path):
    config = RunPilotConfig.model_validate({"security": {"auth_enabled": True}})
    asset_db = AssetDB(tmp_path / "assets.db")
    asset_db.connect()
    asset_db._conn = _reopen_mt(asset_db._conn, asset_db.db_path)
    asset_db.create_asset(Asset(
        id="capper", parent_id=None, asset_type="equipment", name="Capper"))
    ts_db = TimeSeriesDB(tmp_path / "ts.duckdb")
    ts_db.connect()
    auth_db = AuthDB(tmp_path / "auth.db", session_ttl_s=3600)
    auth_db.connect()
    auth_db._conn = _reopen_mt(auth_db._conn, auth_db.db_path)
    audit = AuditLog(tmp_path / "audit.db")
    audit.connect()
    audit._conn = _reopen_mt(audit._conn, audit.db_path)
    auth_db.create_user("op", "operator12345!", Role.operator)
    auth_db.create_user("op2", "operator22345!", Role.operator)
    auth_db.create_user("view", "viewer1234567!", Role.viewer)
    auth_db.create_user("boss", "admin12345678!", Role.admin)
    app = create_app(config, asset_db, ts_db, auth_db, audit)
    client = TestClient(app)
    yield client, asset_db, audit
    for db in (asset_db, ts_db, auth_db, audit):
        db.close()


def _auth(client, user="op", pw="operator12345!"):
    token = client.post(
        "/login", json={"username": user, "password": pw}
    ).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_capture_comment_resolve_flow(log_client):
    client, _, audit = log_client
    h = _auth(client)
    # operator logs work in seconds
    r = client.post("/api/plant-log", json={
        "title": "Capper jam cleared", "body": "Cleared chute, realigned star",
        "category": "fix", "asset_id": "capper", "tags": ["jam"],
    }, headers=h)
    assert r.status_code == 201
    eid = r.json()["id"]
    assert r.json()["author"] == "op"
    # another tech comments
    h2 = _auth(client, "op2", "operator22345!")
    assert client.post(f"/api/plant-log/{eid}/comment",
                       json={"body": "Ran clean next shift"},
                       headers=h2).status_code == 201
    got = client.get(f"/api/plant-log/{eid}", headers=h).json()
    assert len(got["comments"]) == 1 and got["comments"][0]["author"] == "op2"
    # resolve
    r = client.post(f"/api/plant-log/{eid}/status",
                    json={"status": "resolved"}, headers=h)
    assert r.json()["status"] == "resolved"
    # list + filter + search
    entries = client.get("/api/plant-log?q=capper", headers=h).json()["entries"]
    assert entries[0]["comment_count"] == 1
    assert client.get(
        "/api/plant-log?asset_id=capper&status=resolved", headers=h
    ).json()["entries"][0]["id"] == eid
    assert any(e.action == "plant_log_create" for e in audit.query())


def test_capture_validation_and_rbac(log_client):
    client, *_ = log_client
    h = _auth(client)
    assert client.post("/api/plant-log", json={"title": ""},
                       headers=h).status_code == 400
    assert client.post("/api/plant-log", json={"title": "x", "category": "bad"},
                       headers=h).status_code == 400
    assert client.post("/api/plant-log",
                       json={"title": "x", "asset_id": "ghost"},
                       headers=h).status_code == 400
    # viewers can read but not write
    hv = _auth(client, "view", "viewer1234567!")
    assert client.get("/api/plant-log", headers=hv).status_code == 200
    assert client.post("/api/plant-log", json={"title": "x"},
                       headers=hv).status_code == 403


def test_delete_author_or_engineer_only(log_client):
    client, *_ = log_client
    h = _auth(client)
    eid = client.post("/api/plant-log", json={"title": "note"},
                      headers=h).json()["id"]
    # another operator (not author, not engineer) cannot delete
    h2 = _auth(client, "op2", "operator22345!")
    assert client.delete(f"/api/plant-log/{eid}", headers=h2).status_code == 403
    # admin can
    hb = _auth(client, "boss", "admin12345678!")
    assert client.delete(f"/api/plant-log/{eid}", headers=hb).status_code == 200
    assert client.get(f"/api/plant-log/{eid}", headers=h).status_code == 404


async def test_search_plant_log_tool(log_client):
    from runpilot.ai.agent.loop import PendingActions
    from runpilot.ai.agent.tools import ToolContext, build_registry

    client, asset_db, audit = log_client
    eid = asset_db.create_log_entry({
        "title": "Bearing replaced on capper", "body": "6205-2Z x4, greased",
        "category": "fix", "asset_id": "capper", "author": "op"})
    asset_db.add_log_comment(eid, "op2", "vibration back to 1.9 mm/s")
    reg = build_registry()
    from runpilot.security.auth import User
    ctx = ToolContext(
        user=User(id=1, username="op", role=Role.operator, created_at=""),
        asset_db=asset_db, ts_db=None, audit=audit, config=client.app.state.config,
        pending=PendingActions(ttl_s=60),
    )
    out = await reg.dispatch("search_plant_log", {"query": "bearing"}, ctx)
    assert "Bearing replaced" in out and "6205-2Z" in out
    assert "1.9 mm/s" in out  # comment thread included
    # attribution: the entry names its author and each comment names its own
    assert '"logged_by": "op"' in out
    assert '"by": "op2"' in out


async def test_get_live_values_tool(log_client):
    from runpilot.ai.agent.loop import PendingActions
    from runpilot.ai.agent.tools import ToolContext, build_registry
    from runpilot.drivers.base import Quality, TagReading
    from runpilot.security.auth import User

    client, asset_db, audit = log_client

    class FakeLive:
        last = {
            ("capper", "capper_vibration"): TagReading.now(
                tag_id="capper_vibration", value=6.9, raw_value=6.9,
                quality=Quality.GOOD, unit="mm/s", data_type="float32",
                device_id="capper", sequence=1),
            ("filler", "fill_volume"): TagReading.now(
                tag_id="fill_volume", value=499.8, raw_value=499.8,
                quality=Quality.GOOD, unit="ml", data_type="float32",
                device_id="filler", sequence=2),
        }

    reg = build_registry()
    base = dict(asset_db=asset_db, ts_db=None, audit=audit,
                config=client.app.state.config,
                pending=PendingActions(ttl_s=60),
                user=User(id=1, username="op", role=Role.operator, created_at=""))
    ctx = ToolContext(live=FakeLive(), **base)
    out = await reg.dispatch("get_live_values", {"tag": "vibration"}, ctx)
    assert "capper_vibration" in out and "6.9" in out and "fill_volume" not in out
    # no live feed → graceful, not an error
    ctx2 = ToolContext(live=None, **base)
    assert "No live values" in await reg.dispatch("get_live_values", {}, ctx2)


async def test_agent_answers_at_tool_limit(log_client):
    """At the iteration cap the agent must synthesize an answer, not emit the
    old canned 'stopped after the tool-call limit' message."""
    from runpilot.ai.agent.loop import PendingActions, run_agent
    from runpilot.ai.agent.tools import ToolContext, build_registry
    from runpilot.ai.llm.provider import ChatResult, ToolCall
    from runpilot.security.auth import User
    from tests.test_agent import FakeChatLLM

    client, asset_db, audit = log_client
    full = RunPilotConfig.model_validate(
        {"ai": {"agent": {"max_tool_iterations": 2}}})
    endless = ChatResult(content="", tool_calls=[
        ToolCall(id="1", name="get_asset_tree", args={})],
        raw_message={"role": "assistant", "content": "", "tool_calls": []})
    final = ChatResult(content="Based on the data, the capper is healthy.")
    # 2 tool rounds, then the forced no-tools synthesis call returns `final`
    llm = FakeChatLLM(full.ai, [endless, endless, final])
    ctx = ToolContext(
        user=User(id=1, username="op", role=Role.operator, created_at=""),
        asset_db=asset_db, ts_db=None, audit=audit, config=full,
        pending=PendingActions(ttl_s=60))
    events = []
    async for e in run_agent(llm, build_registry(), ctx,
                             [{"role": "user", "content": "how is the capper?"}]):
        events.append(e)
    texts = [e for e in events if e["type"] == "text"]
    assert texts and "capper is healthy" in texts[-1]["content"]
    assert not any("tool-call limit" in t["content"] for t in texts)


def test_knowledge_delete(log_client, tmp_path):
    client, *_ = log_client
    hb = _auth(client, "boss", "admin12345678!")
    client.app.state.config.ai.knowledge_dir = str(tmp_path / "kb")
    r = client.post("/api/ai/knowledge", json={
        "filename": "pump.md", "content": "# Pump\nMax temp 90C."}, headers=hb)
    assert r.status_code == 200
    docs = client.get("/api/ai/knowledge", headers=hb).json()["documents"]
    assert "pump.md" in docs
    assert client.delete("/api/ai/knowledge/pump.md",
                         headers=hb).status_code == 200
    docs = client.get("/api/ai/knowledge", headers=hb).json()["documents"]
    assert "pump.md" not in docs


# ── robust tool loop + file extraction + charts ─────────────────────

async def test_loop_drops_hallucinated_tool(log_client):
    """A hallucinated tool (e.g. a skill name) must not crash or leak a raw
    provider error — the agent gets a correction and keeps going."""
    from runpilot.ai.agent.loop import PendingActions, run_agent
    from runpilot.ai.agent.tools import ToolContext, build_registry
    from runpilot.ai.llm.provider import ChatResult, ToolCall
    from runpilot.security.auth import User
    from tests.test_agent import FakeChatLLM

    _, asset_db, audit = log_client
    full = RunPilotConfig.model_validate({})
    bogus = ChatResult(content="", tool_calls=[
        ToolCall(id="1", name="diagnose_motor_vibration", args={})],
        raw_message={"role": "assistant", "content": "",
                     "tool_calls": [{"id": "1", "type": "function",
                                     "function": {"name": "diagnose_motor_vibration",
                                                  "arguments": "{}"}}]})
    good = ChatResult(content="The capper looks healthy.")
    llm = FakeChatLLM(full.ai, [bogus, good])
    ctx = ToolContext(
        user=User(id=1, username="op", role=Role.operator, created_at=""),
        asset_db=asset_db, ts_db=None, audit=audit, config=full,
        pending=PendingActions(ttl_s=60))
    events = [e async for e in run_agent(
        llm, build_registry(), ctx, [{"role": "user", "content": "how's the capper?"}])]
    texts = [e for e in events if e["type"] == "text"]
    # no tool_call event for the bogus tool, no raw error, clean final answer
    assert not any(e["type"] == "tool_call" for e in events)
    assert not any(e["type"] == "error" for e in events)
    assert texts[-1]["content"] == "The capper looks healthy."


def test_extract_text_formats():
    import io

    from runpilot.ai.rag.extract import extract_text

    assert "motor_temp" in extract_text("l.csv", b"tag,max\nmotor_temp,85")
    # xlsx
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active; ws.append(["tag", "max"])
    ws.append(["capper_vibration", 7.1])
    buf = io.BytesIO(); wb.save(buf)
    assert "capper_vibration" in extract_text("limits.xlsx", buf.getvalue())
    # docx
    from docx import Document
    doc = Document(); doc.add_paragraph("Rebuild kit VX9-RK")
    db = io.BytesIO(); doc.save(db)
    assert "VX9-RK" in extract_text("m.docx", db.getvalue())
    # provenance heading prepended
    assert extract_text("readme.txt", b"hello").startswith("# readme.txt")


def test_upload_any_file_type(log_client, tmp_path):
    import base64
    import io

    from openpyxl import Workbook

    client, *_ = log_client
    hb = _auth(client, "boss", "admin12345678!")
    client.app.state.config.ai.knowledge_dir = str(tmp_path / "kb")
    wb = Workbook(); wb.active.append(["tag", "max"])
    wb.active.append(["capper_vibration", 7.1])
    buf = io.BytesIO(); wb.save(buf)
    b64 = base64.b64encode(buf.getvalue()).decode()
    r = client.post("/api/ai/knowledge",
                    json={"filename": "limits.xlsx", "file_b64": b64}, headers=hb)
    assert r.status_code == 200
    docs = client.get("/api/ai/knowledge", headers=hb).json()["documents"]
    assert "limits.md" in docs  # stored as .md so it re-ingests

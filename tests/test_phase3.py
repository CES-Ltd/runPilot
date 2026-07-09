"""Tests for Phase 3 — AI/code transforms, PLC destinations, stream
connectors, and the workflow generator."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from runpilot.config.schema import (
    ConnectorConfig,
    RunPilotConfig,
    WorkflowConfig,
)
from runpilot.workflow.engine import WorkflowEngine
from runpilot.workflow.transforms import (
    TRANSFORM_REGISTRY,
    TRANSFORM_SCHEMAS,
    ai_analyze,
    anomaly_detect,
    expression,
)


def _r(value, tag="t1", ts=1.0):
    return {"tag_id": tag, "device_id": "d1", "value": value,
            "timestamp": ts, "quality": "good", "unit": ""}


# ── expression (code transform) ────────────────────────────────────

async def test_expression_rewrites_and_filters():
    readings = [_r(10.0), _r(30.0)]
    out = await expression(readings, {
        "expression": "value * 1.8 + 32", "where": "value > 20",
    })
    assert len(out) == 1
    assert out[0]["value"] == pytest.approx(30.0 * 1.8 + 32)


async def test_expression_rejects_unsafe_code():
    with pytest.raises(Exception):
        await expression([_r(1.0)], {
            "expression": "__import__('os').system('true')",
        })


# ── anomaly_detect ─────────────────────────────────────────────────

async def test_anomaly_detect_flags_outlier():
    params = {"zscore_threshold": 2.0, "severity": "high", "_state": {}}
    for i in range(30):
        await anomaly_detect([_r(50.0 + (i % 3) * 0.1, ts=float(i))], params)
    (out,) = await anomaly_detect([_r(500.0, ts=99.0)], params)
    assert out["alarm"]["severity"] == "high"
    assert out["anomaly_score"] > 2.0


# ── ai_analyze ─────────────────────────────────────────────────────

async def test_ai_analyze_calls_llm_with_stats_and_cooldown():
    llm = AsyncMock()
    llm.generate.return_value = "Motors look fine."
    params = {"prompt": "check the motors", "interval_s": 0,
              "_services": {"llm": llm}, "_state": {}}
    out = await ai_analyze([_r(42.0)], params)
    assert out[-1]["ai_insight"] == "Motors look fine."
    sent = llm.generate.await_args.args[0]
    assert "check the motors" in sent and "42.0" in sent
    # cooldown: second call within interval_s=300 must not call again
    params["interval_s"] = 300
    await ai_analyze([_r(43.0)], params)
    assert llm.generate.await_count == 1


async def test_ai_analyze_no_llm_is_passthrough():
    out = await ai_analyze([_r(1.0)], {"_state": {}, "_services": {}})
    assert out[0]["value"] == 1.0 and "ai_insight" not in out[0]


async def test_engine_injects_services():
    cfg = WorkflowConfig.model_validate({
        "id": "w", "name": "W",
        "transforms": [{"id": "a", "type": "ai_analyze",
                        "params": {"interval_s": 0}}],
    })
    llm = AsyncMock()
    llm.generate.return_value = "insight"
    engine = WorkflowEngine(cfg, services={"llm": llm})
    out = await engine.execute([_r(5.0)])
    assert out[-1]["ai_insight"] == "insight"


def test_new_transforms_registered_with_schemas():
    for name in ("expression", "anomaly_detect", "ai_analyze"):
        assert name in TRANSFORM_REGISTRY and name in TRANSFORM_SCHEMAS


# ── stream connectors ──────────────────────────────────────────────

def test_connector_registry_pip_hint(monkeypatch):
    from runpilot.connectors import registry

    def _boom(name):
        raise ImportError("nope", name="aiokafka")

    monkeypatch.setattr(registry.importlib, "import_module", _boom)
    cfg = ConnectorConfig.model_validate({
        "id": "k1", "type": "kafka", "kafka": {"topic": "t"},
    })
    with pytest.raises(RuntimeError, match="aiokafka"):
        registry.make_connector(cfg)


def test_connector_config_requires_sub_config():
    with pytest.raises(ValueError, match="kinesis config block"):
        ConnectorConfig.model_validate({"id": "x", "type": "kinesis"})


async def test_kafka_connector_sends_keyed_json(monkeypatch):
    from runpilot.connectors import kafka as kafka_mod

    producer = AsyncMock()
    monkeypatch.setattr(
        kafka_mod, "AIOKafkaProducer", MagicMock(return_value=producer)
    )
    conn = kafka_mod.KafkaConnector(
        "k1",
        ConnectorConfig.model_validate({
            "id": "k1", "type": "kafka", "kafka": {"topic": "tele"},
        }).kafka,
    )
    await conn.start()
    await conn.send_batch([{"tag_id": "temp", "value": 1.5}])
    topic, payload = producer.send.await_args.args
    assert topic == "tele" and b'"temp"' in payload
    assert producer.send.await_args.kwargs["key"] == b"temp"
    producer.flush.assert_awaited()


async def test_kinesis_connector_chunks_and_raises_on_failures():
    from runpilot.config.schema import KinesisConnectorConfig
    from runpilot.connectors.kinesis import KinesisConnector

    conn = KinesisConnector(
        "kin", KinesisConnectorConfig(stream_name="s", region="us-east-1")
    )
    client = MagicMock()
    client.put_records.return_value = {"FailedRecordCount": 0}
    conn._client = client
    await conn.send_batch([{"tag_id": f"t{i}", "value": i} for i in range(750)])
    assert client.put_records.call_count == 2  # 500 + 250
    first = client.put_records.call_args_list[0].kwargs
    assert len(first["Records"]) == 500
    assert first["Records"][0]["PartitionKey"] == "t0"

    client.put_records.return_value = {"FailedRecordCount": 3}
    with pytest.raises(IOError, match="rejected 3"):
        await conn.send_batch([{"tag_id": "x", "value": 1}])


# ── PLC write destination ──────────────────────────────────────────

PLC_WF = {
    "id": "cool-control", "name": "Cooling control",
    "sources": ["d1.temp"],
    "transforms": [{"id": "e", "type": "expression",
                    "params": {"expression": "value"}}],
    "destinations": ["plc:d1.setpoint"],
}


def _plc_config(**security):
    return RunPilotConfig.model_validate({
        "devices": [{
            "id": "d1", "name": "D", "driver": "modbus_tcp", "host": "h",
            "poll_groups": [{"name": "g", "tags": [
                {"name": "temp", "address": "40001"},
                {"name": "setpoint", "address": "40010", "writable": True},
            ]}],
        }],
        "security": {"auth_enabled": True, **security},
    })


async def test_runner_plc_write_through_guard(tmp_path):
    import asyncio

    from runpilot.db.sqlite import AssetDB
    from runpilot.security.audit import AuditLog
    from runpilot.security.write_guard import WriteGuard
    from runpilot.workflow.runner import WorkflowRunner
    from tests.test_runtime_assembly import _reading
    from tests.test_workflow_api import FakeBus

    config = _plc_config(plc_write_enabled=True, plc_write_from_workflows=True)
    db = AssetDB(tmp_path / "a.db")
    db.connect()
    audit = AuditLog(tmp_path / "audit.db")
    audit.connect()
    driver = AsyncMock()
    manager = MagicMock()
    manager.get_driver.return_value = driver

    runner = WorkflowRunner(
        FakeBus(), db, {}, batch_window_s=0.05,
        config=config, driver_manager=manager,
        write_guard=WriteGuard(config.security, audit),
    )
    await runner.start(seed=[WorkflowConfig.model_validate(PLC_WF)])
    cb = runner._bus.subs["enriched.d1.temp"]
    await cb(_reading(tag_id="temp", value=22.5))
    await asyncio.sleep(0.15)
    driver.write_tag.assert_awaited_with("setpoint", 22.5)
    assert runner.status("cool-control")["plc_writes"] == 1
    assert any(e.action == "plc_write_attempt" for e in audit.query())
    await runner.stop()
    db.close()
    audit.close()


async def test_runner_plc_write_blocked_by_killswitch(tmp_path):
    import asyncio

    from runpilot.db.sqlite import AssetDB
    from runpilot.security.audit import AuditLog
    from runpilot.security.write_guard import WriteGuard
    from runpilot.workflow.runner import WorkflowRunner
    from tests.test_runtime_assembly import _reading
    from tests.test_workflow_api import FakeBus

    config = _plc_config(plc_write_enabled=True)  # from_workflows stays False
    db = AssetDB(tmp_path / "a.db")
    db.connect()
    audit = AuditLog(tmp_path / "audit.db")
    audit.connect()
    driver = AsyncMock()
    manager = MagicMock()
    manager.get_driver.return_value = driver

    runner = WorkflowRunner(
        FakeBus(), db, {}, batch_window_s=0.05,
        config=config, driver_manager=manager,
        write_guard=WriteGuard(config.security, audit),
    )
    await runner.start(seed=[WorkflowConfig.model_validate(PLC_WF)])
    await runner._bus.subs["enriched.d1.temp"](_reading(tag_id="temp"))
    await asyncio.sleep(0.15)
    driver.write_tag.assert_not_awaited()
    assert "blocked" in runner.status("cool-control")["last_error"]
    await runner.stop()
    db.close()
    audit.close()


# ── deploy validation for plc destinations (API level) ─────────────

@pytest.fixture()
def plc_client(tmp_path):
    from starlette.testclient import TestClient

    from runpilot.api.app import create_app
    from runpilot.config.schema import Role
    from runpilot.db.sqlite import AssetDB
    from runpilot.db.timeseries import TimeSeriesDB
    from runpilot.security.audit import AuditLog
    from runpilot.security.auth import AuthDB
    from tests.test_api import _reopen_mt

    config = _plc_config(
        plc_write_enabled=True, plc_write_from_workflows=True
    )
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
    auth_db.create_user("boss", "admin12345678!", Role.admin)
    auth_db.create_user("eng", "engineer12345!", Role.engineer)
    app = create_app(config, asset_db, ts_db, auth_db, audit)
    client = TestClient(app)
    yield client
    for d in (asset_db, ts_db, auth_db, audit):
        d.close()


def _auth(client, user, pw):
    token = client.post(
        "/login", json={"username": user, "password": pw}
    ).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_plc_dest_deploy_requires_plc_write_permission(plc_client):
    # engineer has manage_workflows but NOT plc_write → rejected
    resp = plc_client.put(
        "/api/workflows/cool-control",
        json={"config": PLC_WF},
        headers=_auth(plc_client, "eng", "engineer12345!"),
    )
    assert resp.status_code == 400
    assert "plc_write permission" in resp.json()["detail"]
    # admin can deploy
    resp = plc_client.put(
        "/api/workflows/cool-control",
        json={"config": PLC_WF},
        headers=_auth(plc_client, "boss", "admin12345678!"),
    )
    assert resp.status_code == 200


def test_plc_dest_requires_writable_tag(plc_client):
    bad = {**PLC_WF, "destinations": ["plc:d1.temp"]}  # temp not writable
    resp = plc_client.put(
        "/api/workflows/cool-control",
        json={"config": bad},
        headers=_auth(plc_client, "boss", "admin12345678!"),
    )
    assert resp.status_code == 400
    assert "not marked writable" in resp.json()["detail"]


# ── workflow generator ─────────────────────────────────────────────

def test_generate_workflow_retries_then_succeeds(plc_client, tmp_path):
    import json as _json

    from runpilot.ai.llm.provider import ChatResult
    from tests.test_agent import FakeChatLLM

    app = plc_client.app
    good = _json.dumps({
        "id": "gen-wf", "name": "Generated", "enabled": True,
        "sources": ["d1.temp"],
        "transforms": [
            {"id": "avg", "type": "rolling_average",
             "params": {"window_size": 5}, "inputs": []},
        ],
        "destinations": [], "error_policy": "skip_and_log",
    })
    app.state.llm = FakeChatLLM(app.state.config.ai, [
        ChatResult(content='{"id": "bad", "name": "Bad", "transforms": '
                           '[{"id": "x", "type": "not_a_transform"}]}'),
        ChatResult(content=f"Here you go:\n{good}"),
    ])
    resp = plc_client.post(
        "/api/ai/generate-workflow",
        json={"prompt": "average the temperature"},
        headers=_auth(plc_client, "boss", "admin12345678!"),
    )
    assert resp.status_code == 200
    cfg = resp.json()["config"]
    assert cfg["id"] == "gen-wf"
    assert cfg["transforms"][0]["type"] == "rolling_average"
    # retry happened: the second LLM call saw the validation error
    assert len(app.state.llm.calls) == 2
    assert "not_a_transform" in str(app.state.llm.calls[1])


def test_generate_workflow_degraded_llm_503(plc_client):
    from tests.test_agent import FakeChatLLM

    app = plc_client.app
    app.state.llm = FakeChatLLM(app.state.config.ai, [])  # all providers fail
    resp = plc_client.post(
        "/api/ai/generate-workflow",
        json={"prompt": "anything"},
        headers=_auth(plc_client, "boss", "admin12345678!"),
    )
    assert resp.status_code == 503


# ── code generator (Write with AI) ─────────────────────────────────

def test_generate_code_compile_check_retries(plc_client):
    from runpilot.ai.llm.provider import ChatResult
    from tests.test_agent import FakeChatLLM

    app = plc_client.app
    good = (
        "def transform(readings, state):\n"
        "    for r in readings:\n"
        "        r[\"value\"] = r[\"value\"] * 2\n"
        "    return readings"
    )
    app.state.llm = FakeChatLLM(app.state.config.ai, [
        ChatResult(content="def transform(readings state):\n    return"),
        ChatResult(content=f"```python\n{good}\n```"),
    ])
    resp = plc_client.post(
        "/api/ai/generate-code",
        json={"node_type": "python_code", "instruction": "double the value"},
        headers=_auth(plc_client, "boss", "admin12345678!"),
    )
    assert resp.status_code == 200
    assert "def transform" in resp.json()["code"]
    assert "```" not in resp.json()["code"]  # fences stripped
    assert len(app.state.llm.calls) == 2  # compile error triggered retry


def test_generate_code_expression_no_compile_check(plc_client):
    from runpilot.ai.llm.provider import ChatResult
    from tests.test_agent import FakeChatLLM

    app = plc_client.app
    app.state.llm = FakeChatLLM(app.state.config.ai, [
        ChatResult(content="value * 1.8 + 32"),
    ])
    resp = plc_client.post(
        "/api/ai/generate-code",
        json={"node_type": "expression", "instruction": "c to f"},
        headers=_auth(plc_client, "boss", "admin12345678!"),
    )
    assert resp.status_code == 200
    assert resp.json()["code"] == "value * 1.8 + 32"


def test_custom_code_deploy_gates(plc_client):
    # syntax error rejected at deploy
    bad_wf = {
        "id": "code-wf", "name": "Code", "sources": ["d1.temp"],
        "transforms": [{"id": "c", "type": "python_code",
                        "params": {"code": "def transform(:"}}],
        "destinations": [],
    }
    resp = plc_client.put(
        "/api/workflows/code-wf", json={"config": bad_wf},
        headers=_auth(plc_client, "boss", "admin12345678!"),
    )
    assert resp.status_code == 400
    assert "syntax error" in resp.json()["detail"]
    # kill-switch rejects any python_code node
    plc_client.app.state.config.security.custom_code_enabled = False
    ok_wf = {**bad_wf, "transforms": [{
        "id": "c", "type": "python_code",
        "params": {"code": "def transform(readings, state):\n    return readings"},
    }]}
    resp = plc_client.put(
        "/api/workflows/code-wf", json={"config": ok_wf},
        headers=_auth(plc_client, "boss", "admin12345678!"),
    )
    assert resp.status_code == 400
    assert "custom_code_enabled" in resp.json()["detail"]

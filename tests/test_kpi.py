"""Tests for the KPI framework — service accumulators, storage, routes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from runpilot.config.schema import RunPilotConfig
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.drivers.base import Quality, TagReading
from runpilot.kpi import KPIService
from runpilot.models.asset import Asset, TagBinding, TagClass


@pytest.fixture()
def dbs(tmp_path):
    asset_db = AssetDB(tmp_path / "a.db")
    asset_db.connect()
    ts_db = TimeSeriesDB(tmp_path / "ts.duckdb")
    ts_db.connect()
    asset_db.create_asset(Asset(id="line-1", asset_type="line", name="Line 1",
                                metadata={"ideal_rate_per_min": 600}))
    asset_db.create_asset(Asset(
        id="eq-1", parent_id="line-1", asset_type="equipment", name="Filler",
    ))
    for tag, cls in (
        ("run", TagClass.run_state), ("good", TagClass.good_count),
        ("rej", TagClass.reject_count), ("kw", TagClass.power_kw),
        ("vib", TagClass.vibration),
    ):
        asset_db.save_binding(TagBinding(
            asset_id="eq-1", device_id="d1", tag_name=tag, tag_class=cls,
        ))
    asset_db.save_binding(TagBinding(
        asset_id="eq-1", device_id="d1", tag_name="fill",
        tag_class=TagClass.quality_measurement,
        params={"usl": 503, "lsl": 497},
    ))
    yield asset_db, ts_db
    asset_db.close()
    ts_db.close()


def _reading(tag, value, ts):
    return TagReading(
        timestamp_utc=ts, tag_id=tag, value=value, raw_value=value,
        quality=Quality.GOOD, unit="", data_type="float32",
        device_id="d1", sequence=1,
    )


@pytest.fixture()
def svc(dbs):
    asset_db, ts_db = dbs
    config = RunPilotConfig.model_validate({})
    s = KPIService(bus=None, asset_db=asset_db, ts_db=ts_db, config=config)
    s.reload_bindings()
    return s


async def test_oee_pipeline(svc, dbs):
    _, ts_db = dbs
    t0 = datetime.now(timezone.utc)
    # 60s window: runs 45s of 60 (availability .75), counters 300 good /
    # 100 reject over the window (quality .75); ideal 600/min → perf
    # (400)/(600*1) → .6667 — but wall time counts only run_state samples
    for i in range(61):
        ts = t0 + timedelta(seconds=i)
        run = 1.0 if i < 45 else 0.0
        await svc.on_reading(_reading("run", run, ts))
    await svc.on_reading(_reading("good", 1000.0, t0))
    await svc.on_reading(_reading("good", 1300.0, t0 + timedelta(seconds=60)))
    await svc.on_reading(_reading("rej", 50.0, t0))
    await svc.on_reading(_reading("rej", 150.0, t0 + timedelta(seconds=60)))
    await svc._flush()

    got = {v["kpi"]: v["value"] for v in ts_db.kpi_latest(asset_id="eq-1")}
    assert got["oee_availability"] == pytest.approx(0.75, abs=0.01)
    assert got["oee_quality"] == pytest.approx(0.75, abs=0.01)
    assert got["oee_performance"] == pytest.approx(400 / 600, abs=0.01)
    assert got["oee"] == pytest.approx(
        got["oee_availability"] * got["oee_performance"] * got["oee_quality"],
        abs=0.01,
    )
    # parent rollup
    parent = {v["kpi"]: v for v in ts_db.kpi_latest(asset_id="line-1")}
    assert "oee" in parent


async def test_counter_reset_handled(svc, dbs):
    _, ts_db = dbs
    t0 = datetime.now(timezone.utc)
    await svc.on_reading(_reading("good", 500.0, t0))
    await svc.on_reading(_reading("good", 20.0, t0 + timedelta(seconds=1)))
    acc = svc._get_acc("eq-1")
    # reset → delta = new value, not negative
    assert acc.counter_delta["good_count"] == pytest.approx(20.0)


async def test_unbound_and_power_and_cpk(svc, dbs):
    _, ts_db = dbs
    t0 = datetime.now(timezone.utc)
    await svc.on_reading(_reading("ghost", 1.0, t0))  # unbound → ignored
    for i in range(4):
        await svc.on_reading(_reading("kw", 50.0 + i, t0))
    for i in range(40):
        await svc.on_reading(_reading("fill", 500.0 + (i % 3) - 1, t0))
    await svc._flush()
    got = {v["kpi"]: v["value"] for v in ts_db.kpi_latest(asset_id="eq-1")}
    assert got["power_avg"] == pytest.approx(51.5)
    assert got["cpk"] > 1.0  # well inside 497-503
    assert not ts_db.kpi_latest(asset_id="ghost")


async def test_health_score_and_alarm(dbs):
    asset_db, ts_db = dbs
    config = RunPilotConfig.model_validate({})
    svc = KPIService(bus=None, asset_db=asset_db, ts_db=ts_db, config=config)
    svc.reload_bindings()
    t0 = datetime.now(timezone.utc)
    # baseline vibration then a hard step-change → anomalies + trend
    for i in range(60):
        await svc.on_reading(_reading("vib", 2.0 + (i % 5) * 0.02,
                                      t0 + timedelta(seconds=i)))
    for i in range(60):
        await svc.on_reading(_reading("vib", 9.0 + (i % 5) * 0.3,
                                      t0 + timedelta(seconds=60 + i)))
    await svc._flush()
    got = {v["kpi"]: v["value"] for v in ts_db.kpi_latest(asset_id="eq-1")}
    assert got["health_score"] < 90
    if got["health_score"] < 50:  # alarm path
        row = asset_db.conn.execute(
            "SELECT * FROM alarms WHERE tag_id = 'health:eq-1'"
        ).fetchone()
        assert row is not None and row["category"] == "health"


async def test_energy_overspend_alarm(svc, dbs):
    asset_db, ts_db = dbs
    asset_db.save_binding(TagBinding(
        asset_id="eq-1", device_id="d1", tag_name="kwh",
        tag_class=TagClass.energy_kwh,
    ))
    svc.reload_bindings()
    t0 = datetime.now(timezone.utc)
    # window 1: baseline 1 kWh
    await svc.on_reading(_reading("kwh", 100.0, t0))
    await svc.on_reading(_reading("kwh", 101.0, t0 + timedelta(seconds=30)))
    await svc._flush()
    # window 2: 3 kWh — 3x baseline → overspend alarm
    await svc.on_reading(_reading("kwh", 104.0, t0 + timedelta(seconds=60)))
    await svc._flush()
    row = asset_db.conn.execute(
        "SELECT * FROM alarms WHERE category = 'energy'"
    ).fetchone()
    assert row is not None
    assert "overspend" in row["message"].lower()


def test_kpi_storage_roundtrip(dbs):
    _, ts_db = dbs
    now = datetime.now(timezone.utc)
    ts_db.insert_kpis([
        {"ts": now - timedelta(minutes=2), "kpi": "oee", "asset_id": "a",
         "value": 0.8},
        {"ts": now, "kpi": "oee", "asset_id": "a", "value": 0.9},
        {"ts": now, "kpi": "oee", "asset_id": "b", "value": 0.7},
    ])
    latest = ts_db.kpi_latest(kpi="oee")
    assert {(v["asset_id"], v["value"]) for v in latest} == {("a", 0.9), ("b", 0.7)}
    rng = ts_db.kpi_range("oee", "a", now - timedelta(hours=1), now)
    assert [r["value"] for r in rng] == [0.8, 0.9]


def test_kpi_routes(dbs, tmp_path):
    from starlette.testclient import TestClient

    from runpilot.api.app import create_app
    from runpilot.config.schema import Role
    from runpilot.security.audit import AuditLog
    from runpilot.security.auth import AuthDB
    from tests.test_api import _reopen_mt

    asset_db, ts_db = dbs
    asset_db._conn = _reopen_mt(asset_db._conn, asset_db.db_path)
    auth_db = AuthDB(tmp_path / "auth.db", session_ttl_s=3600)
    auth_db.connect()
    auth_db._conn = _reopen_mt(auth_db._conn, auth_db.db_path)
    audit = AuditLog(tmp_path / "audit.db")
    audit.connect()
    audit._conn = _reopen_mt(audit._conn, audit.db_path)
    auth_db.create_user("v", "viewer1234567!", Role.viewer)
    now = datetime.now(timezone.utc)
    ts_db.insert_kpis([{"ts": now, "kpi": "oee", "asset_id": "line-1",
                        "value": 0.85}])
    app = create_app(RunPilotConfig.model_validate({}), asset_db, ts_db,
                     auth_db, audit)
    client = TestClient(app)
    token = client.post("/login", json={
        "username": "v", "password": "viewer1234567!",
    }).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    assert "oee" in client.get("/api/kpi/defs", headers=h).json()["kpis"]
    vals = client.get("/api/kpi/latest?kpi=oee", headers=h).json()["values"]
    assert vals[0]["value"] == 0.85
    rng = client.get(
        "/api/kpi/range?kpi=oee&asset_id=line-1"
        f"&start={(now - timedelta(hours=1)).isoformat()}"
        f"&end={now.isoformat()}".replace("+", "%2B"),
        headers=h,
    )
    assert rng.status_code == 200 and len(rng.json()["values"]) == 1
    auth_db.close()
    audit.close()

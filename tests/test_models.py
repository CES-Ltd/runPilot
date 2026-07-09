"""Tests for data models and DB layers."""

from datetime import datetime, timezone

import pytest

from runpilot.models.alarm import Alarm, AlarmState
from runpilot.models.asset import Asset, AssetType
from runpilot.models.production import ProductionRun


def test_asset_isa95_level():
    a = Asset(id="p1", asset_type=AssetType.plant, name="Plant 1")
    assert a.isa95_level == 0
    s = Asset(
        id="s1", parent_id="e1",
        asset_type=AssetType.sensor, name="Temp"
    )
    assert s.isa95_level == 5


def test_alarm_valid_transitions():
    a = Alarm(
        id="a1", tag_id="t1", device_id="d1",
        severity="high", category="process",
        message="over temp", trigger_value=90.0, threshold=85.0,
    )
    assert a.state == AlarmState.active
    a.transition(AlarmState.acknowledged)
    assert a.state == AlarmState.acknowledged
    assert a.acknowledged_at is not None
    a.transition(AlarmState.cleared)
    assert a.state == AlarmState.cleared
    assert a.cleared_at is not None


def test_alarm_invalid_transition():
    a = Alarm(
        id="a2", tag_id="t1", device_id="d1",
        severity="low", category="equipment",
        message="test", trigger_value=1.0, threshold=2.0,
    )
    a.transition(AlarmState.cleared)  # active→cleared = auto-clear (legal)
    with pytest.raises(ValueError, match="Invalid transition"):
        a.transition(AlarmState.acknowledged)  # cleared is terminal


def test_alarm_auto_clear_from_active():
    # ISA-18.2-lite: return-to-normal may clear an unacked alarm; the
    # timestamps must record it
    a = Alarm(
        id="a3", tag_id="t1", device_id="d1",
        severity="info", category="quality",
        message="test", trigger_value=1.0, threshold=2.0,
    )
    a.transition(AlarmState.cleared)
    assert a.cleared_at is not None and a.acknowledged_at is None


def test_oee_calculation():
    run = ProductionRun(
        id="r1", line_id="l1", product="Widget",
        start_time=datetime(2025, 1, 1, 8, 0, tzinfo=timezone.utc),
        end_time=datetime(2025, 1, 1, 16, 0, tzinfo=timezone.utc),
        target_count=1000,
        good_count=850,
        reject_count=50,
        planned_downtime_s=1800.0,
        unplanned_downtime_s=900.0,
    )
    oee = run.oee()
    assert 0 < oee["availability"] <= 1.0
    assert 0 < oee["performance"] <= 1.0
    assert 0 < oee["quality"] <= 1.0
    assert 0 < oee["oee"] <= 1.0
    assert oee["quality"] == round(850 / 900, 4)


def test_oee_zero_target():
    run = ProductionRun(
        id="r2", line_id="l1", product="X",
        start_time=datetime(2025, 1, 1, tzinfo=timezone.utc),
        end_time=datetime(2025, 1, 1, 1, tzinfo=timezone.utc),
        target_count=0,
    )
    assert run.oee()["oee"] == 0.0


def test_sqlite_crud(tmp_path):
    from runpilot.db.sqlite import AssetDB

    db = AssetDB(tmp_path / "test.db")
    db.connect()

    plant = Asset(id="p1", asset_type="plant", name="Factory")
    area = Asset(id="a1", parent_id="p1", asset_type="area", name="Wing A")
    equip = Asset(
        id="e1", parent_id="a1",
        asset_type="equipment", name="Motor"
    )

    db.create_asset(plant)
    db.create_asset(area)
    db.create_asset(equip)

    assert db.get_asset("p1") is not None
    assert db.get_asset("p1").name == "Factory"
    assert len(db.get_children("p1")) == 1
    assert db.get_children("p1")[0].id == "a1"

    path = db.get_path("e1")
    assert [a.id for a in path] == ["p1", "a1", "e1"]

    db.close()


def test_sqlite_1000_assets(tmp_path):
    from runpilot.db.sqlite import AssetDB

    db = AssetDB(tmp_path / "big.db")
    db.connect()

    db.create_asset(Asset(id="root", asset_type="plant", name="Root"))
    for i in range(999):
        db.create_asset(Asset(
            id=f"asset-{i}",
            parent_id="root",
            asset_type="equipment",
            name=f"Equipment {i}",
        ))

    all_assets = db.list_all()
    assert len(all_assets) == 1000
    db.close()


def test_duckdb_insert_query(tmp_path):
    from runpilot.db.timeseries import TimeSeriesDB

    db = TimeSeriesDB(tmp_path / "ts.duckdb")
    db.connect()

    readings = [
        {
            "timestamp": datetime(2025, 1, 1, 10, i // 60, i % 60),
            "tag_id": "temp1",
            "device_id": "d1",
            "value": 20.0 + i * 0.1,
        }
        for i in range(100)
    ]
    db.insert_readings(readings)

    results = db.query_range(
        "temp1",
        datetime(2025, 1, 1, 10, 0, 0),
        datetime(2025, 1, 1, 10, 0, 50),
    )
    assert len(results) == 51
    db.close()

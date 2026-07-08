"""Pipeline stage and connector manager tests — no NATS required."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from runpilot.connectors.base import ConnectorState
from runpilot.connectors.manager import ConnectorManager
from runpilot.drivers.base import Quality, TagReading
from runpilot.pipeline.aggregator import AggregatorStage
from runpilot.pipeline.enricher import EnricherStage
from runpilot.pipeline.validator import ValidatorStage

# fixed epoch base so window arithmetic is deterministic
_BASE = 1704067200.0  # 2024-01-01 00:00:00 UTC


def _r(
    tag_id: str = "temp",
    value: object = 100.0,
    quality: Quality = Quality.GOOD,
    age_s: float = 0.0,
    device_id: str = "dev1",
) -> TagReading:
    ts = datetime.now(timezone.utc) - timedelta(seconds=age_s)
    return TagReading(
        timestamp_utc=ts,
        tag_id=tag_id,
        value=value,
        raw_value=value,
        quality=quality,
        unit="°C",
        data_type="float32",
        device_id=device_id,
        sequence=1,
    )


def _r_at(
    ts_s: float, value: float,
    tag_id: str = "t", device_id: str = "d",
) -> TagReading:
    ts = datetime.fromtimestamp(ts_s, tz=timezone.utc)
    return TagReading(
        timestamp_utc=ts,
        tag_id=tag_id,
        value=value,
        raw_value=value,
        quality=Quality.GOOD,
        unit="",
        data_type="float32",
        device_id=device_id,
        sequence=1,
    )


# ── Validator ────────────────────────────────────────────────────────


class TestValidatorStage:
    async def test_string_coerced_to_float(self):
        out = await ValidatorStage().process(_r(value="42.5"))
        assert out.value == 42.5
        assert out.quality == Quality.GOOD

    async def test_int_coerced_to_float(self):
        out = await ValidatorStage().process(_r(value=42))
        assert isinstance(out.value, float)
        assert out.value == 42.0

    async def test_unconvertible_string_marks_bad(self):
        out = await ValidatorStage().process(_r(value="nope"))
        assert out.quality == Quality.BAD

    async def test_stale_reading_marks_uncertain(self):
        v = ValidatorStage(stale_threshold_s=10.0)
        out = await v.process(_r(age_s=60.0))
        assert out.quality == Quality.UNCERTAIN

    async def test_fresh_reading_not_stale(self):
        v = ValidatorStage(stale_threshold_s=60.0)
        out = await v.process(_r(age_s=1.0))
        assert out.quality == Quality.GOOD

    async def test_hard_limit_exceeded_marks_bad(self):
        v = ValidatorStage(hard_limits={"temp": (0.0, 200.0)})
        out = await v.process(_r(value=300.0))
        assert out.quality == Quality.BAD

    async def test_soft_limit_exceeded_marks_uncertain(self):
        v = ValidatorStage(
            soft_limits={"temp": (0.0, 150.0)},
            hard_limits={"temp": (0.0, 250.0)},
        )
        out = await v.process(_r(value=160.0))
        assert out.quality == Quality.UNCERTAIN

    async def test_in_range_stays_good(self):
        v = ValidatorStage(
            soft_limits={"temp": (0.0, 200.0)},
            hard_limits={"temp": (0.0, 250.0)},
        )
        out = await v.process(_r(value=100.0))
        assert out.quality == Quality.GOOD

    async def test_batch_processes_all(self):
        v = ValidatorStage()
        readings = [_r(value=float(i)) for i in range(5)]
        out = await v.process_batch(readings)
        assert len(out) == 5
        assert all(isinstance(r.value, float) for r in out)


# ── Enricher ─────────────────────────────────────────────────────────


class TestEnricherStage:
    async def test_unit_conversion(self):
        e = EnricherStage(unit_conversions={"temp": (1.8, 32.0, "°F")})
        out = await e.process(_r(tag_id="temp", value=100.0))
        assert pytest.approx(out.value) == 212.0
        assert out.unit == "°F"

    async def test_no_conversion_passthrough(self):
        e = EnricherStage()
        out = await e.process(_r(tag_id="pressure", value=50.0))
        assert out.value == 50.0
        assert out.unit == "°C"

    async def test_computed_tag_sum(self):
        e = EnricherStage(computed_tags={"total": "temp + pressure"})
        await e.process(_r(tag_id="temp", value=100.0))
        await e.process(_r(tag_id="pressure", value=50.0))
        computed = e.compute_tags("dev1", 1)
        assert len(computed) == 1
        assert pytest.approx(computed[0].value) == 150.0
        assert computed[0].tag_id == "total"

    async def test_bad_expression_skipped(self):
        e = EnricherStage(computed_tags={"bad": "undefined_var * 2"})
        computed = e.compute_tags("dev1", 1)
        assert computed == []


# ── Aggregator ───────────────────────────────────────────────────────


class TestAggregatorStage:
    async def test_window_statistics(self):
        agg = AggregatorStage(windows=["1m"])
        # put readings in a window that ended before _BASE + 200
        for v in [10.0, 20.0, 30.0, 40.0, 50.0]:
            await agg.process(_r_at(_BASE + 10.0, v))
        pts = agg.flush_windows(now_s=_BASE + 200)
        assert len(pts) == 1
        pt = pts[0]
        assert pt.min == pytest.approx(10.0)
        assert pt.max == pytest.approx(50.0)
        assert pt.mean == pytest.approx(30.0)
        assert pt.count == 5
        assert pt.first == pytest.approx(10.0)
        assert pt.last == pytest.approx(50.0)

    async def test_open_window_not_flushed(self):
        agg = AggregatorStage(windows=["1h"])
        await agg.process(_r_at(_BASE + 10.0, 42.0))
        # now_s is still in the same hour window
        pts = agg.flush_windows(now_s=_BASE + 30.0)
        assert pts == []

    async def test_deadband_suppresses_duplicate(self):
        agg = AggregatorStage(windows=["1m"], deadband={"t": 100.0})
        # window 1: values around 10
        for v in [10.0, 11.0]:
            await agg.process(_r_at(_BASE + 10.0, v))
        pts1 = agg.flush_windows(now_s=_BASE + 200)
        assert len(pts1) == 1  # first publish always goes through

        # window 2 (next minute): similar mean, within deadband=100
        for v in [10.5]:
            await agg.process(_r_at(_BASE + 70.0, v))
        pts2 = agg.flush_windows(now_s=_BASE + 200)
        assert len(pts2) == 0  # suppressed

    async def test_multiple_windows(self):
        agg = AggregatorStage(windows=["1m", "5m"])
        await agg.process(_r_at(_BASE + 10.0, 42.0))
        pts = agg.flush_windows(now_s=_BASE + 400)
        # both 1m and 5m windows should emit
        assert len(pts) == 2

    async def test_non_numeric_passthrough(self):
        agg = AggregatorStage(windows=["1m"])
        r = _r_at(_BASE + 10.0, 0.0)
        # override value with non-numeric (use constructor directly)
        r2 = TagReading(
            timestamp_utc=r.timestamp_utc,
            tag_id=r.tag_id,
            value="not_a_number",
            raw_value=r.raw_value,
            quality=r.quality,
            unit=r.unit,
            data_type=r.data_type,
            device_id=r.device_id,
            sequence=r.sequence,
        )
        result = await agg.process(r2)
        assert result is r2  # passed through unchanged, not accumulated


# ── ConnectorManager ─────────────────────────────────────────────────


def _mock_connector(send_side_effect=None):
    m = AsyncMock()
    m.connector_id = "test"
    m.start = AsyncMock()
    m.stop = AsyncMock()
    if send_side_effect:
        m.send_batch = AsyncMock(side_effect=send_side_effect)
    else:
        m.send_batch = AsyncMock()
    return m


def _make_manager(connector, buffer_size: int = 100) -> ConnectorManager:
    """Manager with DB wired up but drain loop NOT running — for unit tests."""
    mgr = ConnectorManager(connector, buffer_size=buffer_size, db_path=":memory:")
    mgr._db = sqlite3.connect(":memory:")
    mgr._db.execute(
        "CREATE TABLE IF NOT EXISTS wal "
        "(id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT)"
    )
    mgr._db.execute("PRAGMA journal_mode=WAL")
    mgr._db.commit()
    mgr._state = ConnectorState.RUNNING
    return mgr


class TestConnectorManager:
    async def test_push_and_drain(self):
        conn = _mock_connector()
        mgr = _make_manager(conn)
        await mgr.push([{"v": i} for i in range(10)])
        await mgr._drain_once()
        conn.send_batch.assert_called_once()

    async def test_ring_overflow_spills_to_db(self):
        conn = _mock_connector(send_side_effect=Exception("offline"))
        mgr = _make_manager(conn, buffer_size=5)
        # push 20 items; ring holds 5, rest go to SQLite
        await mgr.push([{"v": i} for i in range(20)])
        h = await mgr.health()
        assert h["ring_size"] == 5
        assert h["db_rows"] == 15

    async def test_send_failure_increments_failures(self):
        conn = _mock_connector(send_side_effect=Exception("fail"))
        mgr = _make_manager(conn)
        await mgr.push([{"v": 1}])
        await mgr._drain_once()
        assert mgr._failures == 1
        assert mgr._state == ConnectorState.RUNNING  # not degraded yet

    async def test_degraded_after_repeated_failures(self):
        conn = _mock_connector(send_side_effect=Exception("fail"))
        mgr = _make_manager(conn)
        for _ in range(5):
            await mgr.push([{"v": 1}])
            await mgr._drain_once()
        assert mgr._state == ConnectorState.DEGRADED

    async def test_suspended_after_many_failures(self):
        conn = _mock_connector(send_side_effect=Exception("fail"))
        mgr = _make_manager(conn)
        for _ in range(12):
            await mgr.push([{"v": 1}])
            await mgr._drain_once()
        assert mgr._state == ConnectorState.SUSPENDED

    async def test_recovery_resets_state(self):
        conn = _mock_connector()
        mgr = _make_manager(conn)
        mgr._state = ConnectorState.DEGRADED
        mgr._failures = 5
        await mgr.push([{"v": 1}])
        await mgr._drain_once()
        assert mgr._state == ConnectorState.RUNNING
        assert mgr._failures == 0

    async def test_drain_falls_back_to_sqlite(self):
        conn = _mock_connector()
        mgr = _make_manager(conn)
        # inject directly into SQLite, ring is empty
        mgr._db.execute("INSERT INTO wal (data) VALUES (?)", ('{"v":1}',))
        mgr._db.commit()
        await mgr._drain_once()
        conn.send_batch.assert_called_once_with([{"v": 1}])

    async def test_health_reports_correct_counts(self):
        conn = _mock_connector(send_side_effect=Exception("fail"))
        mgr = _make_manager(conn, buffer_size=10)
        await mgr.push([{"v": i} for i in range(3)])
        h = await mgr.health()
        assert h["ring_size"] == 3
        assert h["db_rows"] == 0
        assert h["state"] == "running"


# ── Protobuf round-trip ───────────────────────────────────────────────


class TestProtobufRoundTrip:
    def test_reading_to_proto_and_back(self):
        from runpilot.pipeline.bus import proto_to_reading, reading_to_proto

        original = _r(tag_id="pressure", value=42.5, quality=Quality.GOOD)
        pt = reading_to_proto(original)
        recovered = proto_to_reading(pt)

        assert recovered.tag_id == original.tag_id
        assert recovered.device_id == original.device_id
        assert pytest.approx(recovered.value) == 42.5
        assert recovered.quality == Quality.GOOD
        assert recovered.unit == original.unit

    def test_uncertain_quality_round_trips(self):
        from runpilot.pipeline.bus import proto_to_reading, reading_to_proto

        r = _r(quality=Quality.UNCERTAIN)
        assert proto_to_reading(reading_to_proto(r)).quality == Quality.UNCERTAIN

    def test_serialise_deserialise_bytes(self):
        from runpilot.pipeline.bus import reading_to_proto
        from runpilot.proto_gen.runpilot.telemetry.v1.telemetry_pb2 import (
            TelemetryPoint,
        )

        r = _r(value=99.9)
        data = reading_to_proto(r).SerializeToString()
        assert isinstance(data, bytes)
        recovered_pt = TelemetryPoint()
        recovered_pt.ParseFromString(data)
        assert pytest.approx(recovered_pt.value) == 99.9

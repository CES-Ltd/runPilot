"""Tests for edge optimization module."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import duckdb

from runpilot.edge.bandwidth import BandwidthGovernor, Priority
from runpilot.edge.hardware import PROFILES, HardwareProfile, detect, recommend_config
from runpilot.edge.retention import RetentionManager
from runpilot.edge.watchdog import Watchdog

# ── Bandwidth Governor ──────────────────────────────────────────


def test_bandwidth_within_budget():
    gov = BandwidthGovernor(budget_bytes_hr=10000)
    assert gov.request(100)
    assert gov.request(100)


def test_bandwidth_over_budget():
    gov = BandwidthGovernor(budget_bytes_hr=100)
    assert gov.request(100)
    assert not gov.request(100)


def test_bandwidth_p0_never_throttled():
    gov = BandwidthGovernor(budget_bytes_hr=100)
    gov.request(100)
    assert gov.request(1000, priority=Priority.P0_ALARM)


def test_bandwidth_stats():
    gov = BandwidthGovernor(budget_bytes_hr=10000)
    gov.request(500)
    s = gov.stats()
    assert s["used_bytes"] == 500
    assert s["budget_bytes_hr"] == 10000
    assert "utilization_pct" in s


# ── Retention Manager ───────────────────────────────────────────


class _FakeTSDB:
    def __init__(self):
        self.conn = duckdb.connect(":memory:")
        self.conn.execute("""
            CREATE TABLE sensor_readings (
                timestamp TIMESTAMP, tag_id VARCHAR, value DOUBLE
            )
        """)
        self.conn.execute("""
            CREATE TABLE downsampled_1min (
                window_start TIMESTAMP, tag_id VARCHAR, value DOUBLE
            )
        """)
        self.conn.execute("""
            CREATE TABLE downsampled_1hr (
                window_start TIMESTAMP, tag_id VARCHAR, value DOUBLE
            )
        """)
        self.conn.execute("""
            CREATE TABLE aggregates_1d (
                day DATE, tag_id VARCHAR, value DOUBLE
            )
        """)


def test_retention_purge_old_data():
    db = _FakeTSDB()
    old_ts = datetime.now(timezone.utc) - timedelta(days=30)
    new_ts = datetime.now(timezone.utc) - timedelta(hours=1)
    db.conn.execute(
        "INSERT INTO sensor_readings VALUES (?, 't1', 1.0)", [old_ts]
    )
    db.conn.execute(
        "INSERT INTO sensor_readings VALUES (?, 't1', 2.0)", [new_ts]
    )
    mgr = RetentionManager({"sensor_readings": 7})
    results = mgr.purge(db)
    assert results["sensor_readings"] == 1
    remaining = db.conn.execute("SELECT COUNT(*) FROM sensor_readings").fetchone()[0]
    assert remaining == 1


def test_retention_keeps_recent():
    db = _FakeTSDB()
    now = datetime.now(timezone.utc)
    db.conn.execute("INSERT INTO sensor_readings VALUES (?, 't1', 1.0)", [now])
    mgr = RetentionManager()
    results = mgr.purge(db)
    assert results["sensor_readings"] == 0


# ── Watchdog ────────────────────────────────────────────────────


def test_watchdog_disk_check():
    wd = Watchdog()
    disk = wd.check_disk("/")
    assert "total_gb" in disk
    assert "used_pct" in disk
    assert disk["used_pct"] >= 0


def test_watchdog_evaluate_no_alerts():
    wd = Watchdog(disk_warn=99.9, disk_crit=99.99)
    alerts = wd.evaluate("/")
    disk_alerts = [a for a in alerts if a.metric == "disk_pct"]
    assert len(disk_alerts) == 0


def test_watchdog_evaluate_disk_alert():
    wd = Watchdog(disk_warn=0.01, disk_crit=0.02)
    alerts = wd.evaluate("/")
    disk_alerts = [a for a in alerts if a.metric == "disk_pct"]
    assert len(disk_alerts) == 1
    assert disk_alerts[0].level == "critical"


# ── Hardware Profiles ───────────────────────────────────────────


def test_profiles_exist():
    assert "rpi4_4gb" in PROFILES
    assert "rpi5_8gb" in PROFILES
    assert "generic_x86" in PROFILES


def test_detect_returns_profile():
    profile = detect()
    assert isinstance(profile, HardwareProfile)
    assert profile.max_tags > 0


def test_recommend_config_rpi4():
    cfg = recommend_config(PROFILES["rpi4_4gb"])
    assert cfg["ai"]["llm"]["fallback_to_cloud"] is True
    assert cfg["buffer_size"] == 5000


def test_recommend_config_x86():
    cfg = recommend_config(PROFILES["generic_x86"])
    assert cfg["ai"]["llm"]["provider"] == "ollama"
    assert cfg["buffer_size"] == 20000

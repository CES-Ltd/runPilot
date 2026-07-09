"""Tests for cloud sync module."""

from __future__ import annotations

import sqlite3

import pytest

from runpilot.config.schema import SyncConfig
from runpilot.sync.daemon import BackupManager, SyncDaemon, SyncState


@pytest.fixture()
def sync_state(tmp_path):
    state = SyncState(tmp_path / "sync.db")
    state.connect()
    yield state
    state.close()


def test_cursor_round_trip(sync_state):
    sync_state.update_cursor("telemetry", "2025-01-01T00:00:00", seq=42)
    cur = sync_state.get_cursor("telemetry")
    assert cur is not None
    assert cur["last_synced_ts"] == "2025-01-01T00:00:00"
    assert cur["last_synced_seq"] == 42


def test_cursor_missing(sync_state):
    assert sync_state.get_cursor("nonexistent") is None


def test_enqueue_dequeue(sync_state):
    sync_state.enqueue("stream1", {"data": "hello"})
    sync_state.enqueue("stream1", {"data": "world"})
    batch = sync_state.dequeue(10)
    assert len(batch) == 2
    assert batch[0]["payload"]["data"] == "hello"


def test_mark_sent(sync_state):
    sync_state.enqueue("s", {"x": 1})
    batch = sync_state.dequeue()
    sync_state.mark_sent([b["id"] for b in batch])
    assert sync_state.queue_size() == 0


def test_queue_size_and_bytes(sync_state):
    sync_state.enqueue("s", {"key": "value"})
    assert sync_state.queue_size() == 1
    assert sync_state.queue_bytes() > 0


def test_purge_sent(sync_state):
    sync_state.enqueue("s", {"x": 1})
    batch = sync_state.dequeue()
    sync_state.mark_sent([b["id"] for b in batch])
    purged = sync_state.purge_sent(older_than_s=0)
    assert purged == 1


class MockSyncDaemon(SyncDaemon):
    def __init__(self, config, state):
        super().__init__(config, state)
        self.sent_items = []

    async def _send(self, stream, payload):
        self.sent_items.append({"stream": stream, "payload": payload})
        return True


@pytest.mark.asyncio
async def test_sync_once(sync_state):
    daemon = MockSyncDaemon(SyncConfig(), sync_state)
    sync_state.enqueue("tel", {"v": 1})
    sync_state.enqueue("tel", {"v": 2})
    result = await daemon.sync_once()
    assert result["synced"] == 2
    assert result["queue_remaining"] == 0
    assert len(daemon.sent_items) == 2


@pytest.mark.asyncio
async def test_sync_empty_queue(sync_state):
    daemon = MockSyncDaemon(SyncConfig(), sync_state)
    result = await daemon.sync_once()
    assert result["synced"] == 0


@pytest.mark.asyncio
async def test_sync_start_stop(sync_state):
    daemon = MockSyncDaemon(SyncConfig(), sync_state)
    assert not daemon.running
    await daemon.start()
    assert daemon.running
    await daemon.stop()
    assert not daemon.running


def test_backup_and_restore(tmp_path):
    source = tmp_path / "source.db"
    conn = sqlite3.connect(str(source))
    conn.execute("CREATE TABLE t (id INTEGER)")
    conn.execute("INSERT INTO t VALUES (42)")
    conn.commit()
    conn.close()

    mgr = BackupManager(tmp_path / "backups")
    backup_path = mgr.backup_sqlite(source, label="test")
    assert backup_path.exists()
    assert len(mgr.list_backups()) == 1

    restored = tmp_path / "restored.db"
    mgr.restore_sqlite(backup_path, restored)
    conn = sqlite3.connect(str(restored))
    row = conn.execute("SELECT id FROM t").fetchone()
    conn.close()
    assert row[0] == 42


def test_backup_missing_source(tmp_path):
    mgr = BackupManager(tmp_path / "backups")
    with pytest.raises(FileNotFoundError):
        mgr.backup_sqlite(tmp_path / "nope.db")


# ── Transport (_send) + alarm harvest ───────────────────────────────

class _FakeHttp:
    def __init__(self, status=200):
        self.status = status
        self.posts = []

    async def post(self, url, content=None, headers=None):
        self.posts.append({"url": url, "content": content, "headers": headers})
        import types
        return types.SimpleNamespace(status_code=self.status)

    async def aclose(self):
        pass


@pytest.mark.asyncio
async def test_send_https_transport(sync_state):
    daemon = SyncDaemon(
        SyncConfig(enabled=True, transport="https",
                   broker="https://cloud.example.com/ingest"),
        sync_state,
    )
    fake = _FakeHttp()
    daemon._http_client = fake
    ok = await daemon._send("aggregated", {"tag_id": "t1", "value": 1.0})
    assert ok is True
    assert fake.posts[0]["url"] == "https://cloud.example.com/ingest"
    assert fake.posts[0]["headers"]["X-RunPilot-Stream"] == "aggregated"
    # 500 → retryable False, item stays queued
    daemon._http_client = _FakeHttp(status=500)
    assert await daemon._send("aggregated", {"v": 1}) is False


@pytest.mark.asyncio
async def test_send_bandwidth_gates_p1_not_alarms(sync_state):
    cfg = SyncConfig(enabled=True, transport="https", broker="https://x/i",
                     bandwidth_budget_bytes_hr=1)  # ~empty bucket
    daemon = SyncDaemon(cfg, sync_state)
    daemon._governor._tokens = 0.0
    daemon._http_client = _FakeHttp()
    big = {"payload": "x" * 500}
    assert await daemon._send("aggregated", big) is False  # P1 deferred
    assert await daemon._send("alarms", big) is True       # P0 bypasses


def test_harvest_alarms_cursor(tmp_path, sync_state):
    from runpilot.sync.daemon import harvest_alarms

    db = tmp_path / "assets.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE alarms (id TEXT PRIMARY KEY, tag_id TEXT, "
        "device_id TEXT, severity TEXT, category TEXT, message TEXT, "
        "trigger_value REAL, threshold REAL, state TEXT, created_at TEXT, "
        "acknowledged_at TEXT, cleared_at TEXT)"
    )
    conn.execute(
        "INSERT INTO alarms (id, tag_id, device_id, severity, category, "
        "message, state, created_at) VALUES "
        "('a1','t','d','high','process','m','active','2026-07-08T10:00:00')"
    )
    conn.commit()
    conn.close()

    assert harvest_alarms(sync_state, db) == 1
    assert harvest_alarms(sync_state, db) == 0  # cursor advanced
    items = sync_state.dequeue()
    assert items[0]["stream"] == "alarms"
    assert items[0]["payload"]["id"] == "a1"
    assert harvest_alarms(sync_state, tmp_path / "missing.db") == 0

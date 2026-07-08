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

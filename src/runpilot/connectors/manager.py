"""Connector manager — 3-tier buffering and backpressure state machine."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections import deque
from typing import Any

from runpilot.connectors.base import ConnectorState, OutputConnector

_MIN_BACKOFF_S = 1.0
_MAX_BACKOFF_S = 300.0
_DEGRADED_AFTER = 3
_SUSPENDED_AFTER = 10
_DRAIN_BATCH = 500
# ponytail: fixed SQLite cap; raise SQLITE_MAX_ROWS if you need deeper buffering
_SQLITE_MAX_ROWS = 50_000


class ConnectorManager:
    """
    Tier 1: in-memory deque (bounded ring).
    Tier 2: SQLite WAL (overflow spill).
    Tier 3: drop oldest SQLite rows when SQLite cap is reached.

    State machine: INIT → RUNNING ↔ DEGRADED → SUSPENDED → RUNNING (auto-resume).
    """

    def __init__(
        self,
        connector: OutputConnector,
        buffer_size: int = 10_000,
        db_path: str = ":memory:",
    ) -> None:
        self._conn = connector
        self._ring: deque[dict[str, Any]] = deque(maxlen=buffer_size)
        self._db_path = db_path
        self._db: sqlite3.Connection | None = None
        self._state = ConnectorState.INIT
        self._backoff = _MIN_BACKOFF_S
        self._failures = 0
        self._task: asyncio.Task[None] | None = None

    @property
    def state(self) -> ConnectorState:
        return self._state

    async def start(self) -> None:
        self._db = sqlite3.connect(self._db_path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS wal "
            "(id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT)"
        )
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.commit()
        await self._conn.start()
        self._state = ConnectorState.RUNNING
        self._task = asyncio.create_task(self._drain_loop(), name="manager-drain")

    async def stop(self) -> None:
        self._state = ConnectorState.DRAINING
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await self._conn.stop()
        if self._db:
            self._db.close()

    async def push(self, batch: list[dict[str, Any]]) -> None:
        """Accept a batch into the buffer tier that still has room."""
        if self._state == ConnectorState.DRAINING:
            return
        space = (self._ring.maxlen or 0) - len(self._ring)
        if len(batch) <= space:
            self._ring.extend(batch)
        else:
            self._ring.extend(batch[:space])
            self._spill_to_db(batch[space:])

    def _spill_to_db(self, batch: list[dict[str, Any]]) -> None:
        if not self._db or not batch:
            return
        row_count = self._db.execute("SELECT COUNT(*) FROM wal").fetchone()[0]
        overflow = row_count + len(batch) - _SQLITE_MAX_ROWS
        if overflow > 0:
            # drop oldest
            self._db.execute(
                f"DELETE FROM wal WHERE id IN "
                f"(SELECT id FROM wal ORDER BY id LIMIT {overflow})"
            )
        self._db.executemany(
            "INSERT INTO wal (data) VALUES (?)",
            [(json.dumps(item),) for item in batch],
        )
        self._db.commit()

    async def _drain_loop(self) -> None:
        while True:
            try:
                await self._drain_once()
            except asyncio.CancelledError:
                return
            except Exception:
                pass
            await asyncio.sleep(0.1)

    async def _drain_once(self) -> None:
        if self._state in (ConnectorState.SUSPENDED, ConnectorState.DRAINING):
            return

        # collect from ring first
        batch: list[dict[str, Any]] = []
        while self._ring and len(batch) < _DRAIN_BATCH:
            batch.append(self._ring.popleft())

        # fall back to SQLite if ring was empty
        if not batch and self._db:
            rows = self._db.execute(
                "SELECT id, data FROM wal ORDER BY id LIMIT ?", (_DRAIN_BATCH,)
            ).fetchall()
            if rows:
                batch = [json.loads(row[1]) for row in rows]
                ids = [row[0] for row in rows]
                self._db.execute(
                    f"DELETE FROM wal WHERE id IN ({','.join('?' * len(ids))})", ids
                )
                self._db.commit()

        if not batch:
            return

        try:
            await self._conn.send_batch(batch)
            self._failures = 0
            self._backoff = _MIN_BACKOFF_S
            if self._state == ConnectorState.DEGRADED:
                self._state = ConnectorState.RUNNING
        except Exception:
            self._failures += 1
            # ponytail: put-back is safe here — no await between popleft and extendleft
            self._ring.extendleft(reversed(batch))
            if self._failures >= _SUSPENDED_AFTER:
                self._state = ConnectorState.SUSPENDED
                asyncio.create_task(self._auto_resume(), name="manager-resume")
            elif self._failures >= _DEGRADED_AFTER:
                self._state = ConnectorState.DEGRADED

    async def _auto_resume(self) -> None:
        await asyncio.sleep(self._backoff)
        self._backoff = min(self._backoff * 2, _MAX_BACKOFF_S)
        self._failures = 0
        if self._state == ConnectorState.SUSPENDED:
            self._state = ConnectorState.RUNNING

    async def health(self) -> dict[str, Any]:
        db_rows = 0
        if self._db:
            db_rows = self._db.execute("SELECT COUNT(*) FROM wal").fetchone()[0]
        return {
            "connector_id": self._conn.connector_id,
            "state": self._state.value,
            "ring_size": len(self._ring),
            "db_rows": db_rows,
            "failures": self._failures,
            "backoff_s": self._backoff,
        }

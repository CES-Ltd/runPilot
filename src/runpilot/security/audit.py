"""Immutable append-only audit log."""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass
class AuditEntry:
    id: int
    timestamp: str
    user_id: int
    action: str
    target: str
    details: dict[str, Any]
    before_state: dict[str, Any] | None
    after_state: dict[str, Any] | None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '{}',
    before_state TEXT,
    after_state TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(timestamp);
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(user_id);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action);
"""


class AuditLog:
    def __init__(self, db_path: str | Path = "data/audit.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> None:
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()
        os.chmod(self.db_path, 0o600)

    @property
    def conn(self) -> sqlite3.Connection:
        if not self._conn:
            self.connect()
        assert self._conn is not None
        return self._conn

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    def log_event(
        self,
        user_id: int,
        action: str,
        target: str,
        details: dict[str, Any] | None = None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
    ) -> None:
        self.conn.execute(
            "INSERT INTO audit_log "
            "(timestamp, user_id, action, target, "
            "details, before_state, after_state) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                datetime.now(timezone.utc).isoformat(),
                user_id,
                action,
                target,
                json.dumps(details or {}),
                json.dumps(before) if before else None,
                json.dumps(after) if after else None,
            ),
        )
        self.conn.commit()

    def query(
        self,
        start_time: str | None = None,
        end_time: str | None = None,
        user_id: int | None = None,
        action: str | None = None,
        limit: int = 100,
    ) -> list[AuditEntry]:
        clauses: list[str] = []
        params: list[Any] = []
        if start_time:
            clauses.append("timestamp >= ?")
            params.append(start_time)
        if end_time:
            clauses.append("timestamp <= ?")
            params.append(end_time)
        if user_id is not None:
            clauses.append("user_id = ?")
            params.append(user_id)
        if action:
            clauses.append("action = ?")
            params.append(action)
        where = " AND ".join(clauses) if clauses else "1=1"
        params.append(limit)
        rows = self.conn.execute(
            f"SELECT * FROM audit_log WHERE {where} "  # noqa: S608
            "ORDER BY timestamp DESC LIMIT ?",
            params,
        ).fetchall()
        return [
            AuditEntry(
                id=r["id"],
                timestamp=r["timestamp"],
                user_id=r["user_id"],
                action=r["action"],
                target=r["target"],
                details=json.loads(r["details"]),
                before_state=(
                    json.loads(r["before_state"])
                    if r["before_state"]
                    else None
                ),
                after_state=(
                    json.loads(r["after_state"])
                    if r["after_state"]
                    else None
                ),
            )
            for r in rows
        ]

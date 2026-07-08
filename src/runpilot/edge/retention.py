"""Storage retention policy enforcement."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import structlog

log = structlog.get_logger()

DEFAULT_RETENTION = {
    "sensor_readings": 7,
    "downsampled_1min": 30,
    "downsampled_1hr": 90,
    "aggregates_1d": 365,
}

_TS_COLUMNS = {
    "sensor_readings": "timestamp",
    "downsampled_1min": "window_start",
    "downsampled_1hr": "window_start",
    "aggregates_1d": "day",
}


class RetentionManager:
    def __init__(
        self, retention_days: dict[str, int] | None = None
    ) -> None:
        self.retention = {**DEFAULT_RETENTION, **(retention_days or {})}

    def purge(self, ts_db: Any) -> dict[str, int]:
        results: dict[str, int] = {}
        now = datetime.now(timezone.utc)
        for table, days in self.retention.items():
            col = _TS_COLUMNS.get(table, "timestamp")
            cutoff = now - timedelta(days=days)
            try:
                count = ts_db.conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE {col} < ?",  # noqa: S608
                    [cutoff],
                ).fetchone()[0]
                if count > 0:
                    ts_db.conn.execute(
                        f"DELETE FROM {table} WHERE {col} < ?",  # noqa: S608
                        [cutoff],
                    )
                results[table] = count
                log.info(
                    "retention_purge", table=table, deleted=count, cutoff=str(cutoff)
                )
            except Exception:
                log.exception("retention_purge_error", table=table)
                results[table] = 0
        return results

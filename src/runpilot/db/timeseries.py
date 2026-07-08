"""DuckDB time-series layer — single-process gateway."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb


class TimeSeriesDB:
    """Single-process DuckDB gateway for sensor readings."""

    def __init__(self, db_path: str | Path = "data/timeseries.duckdb") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: duckdb.DuckDBPyConnection | None = None

    def connect(self) -> None:
        self._conn = duckdb.connect(str(self.db_path))
        self._init_tables()

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    @property
    def conn(self) -> duckdb.DuckDBPyConnection:
        if not self._conn:
            self.connect()
        assert self._conn is not None
        return self._conn

    def _init_tables(self) -> None:
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS sensor_readings (
                timestamp TIMESTAMP NOT NULL,
                tag_id VARCHAR NOT NULL,
                device_id VARCHAR NOT NULL,
                value DOUBLE,
                raw_value DOUBLE,
                quality VARCHAR,
                unit VARCHAR,
                reading_date DATE GENERATED ALWAYS AS (
                    CAST(timestamp AS DATE)
                )
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS downsampled_1min (
                window_start TIMESTAMP NOT NULL,
                tag_id VARCHAR NOT NULL,
                device_id VARCHAR NOT NULL,
                min_val DOUBLE, max_val DOUBLE,
                mean_val DOUBLE, std_val DOUBLE,
                count BIGINT, first_val DOUBLE, last_val DOUBLE
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS downsampled_1hr (
                window_start TIMESTAMP NOT NULL,
                tag_id VARCHAR NOT NULL,
                device_id VARCHAR NOT NULL,
                min_val DOUBLE, max_val DOUBLE,
                mean_val DOUBLE, std_val DOUBLE,
                count BIGINT, first_val DOUBLE, last_val DOUBLE
            )
        """)
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS aggregates_1d (
                day DATE NOT NULL,
                tag_id VARCHAR NOT NULL,
                device_id VARCHAR NOT NULL,
                min_val DOUBLE, max_val DOUBLE,
                mean_val DOUBLE, std_val DOUBLE,
                count BIGINT, first_val DOUBLE, last_val DOUBLE
            )
        """)

    def insert_readings(
        self, readings: list[dict[str, Any]]
    ) -> None:
        if not readings:
            return
        self.conn.executemany(
            "INSERT INTO sensor_readings "
            "(timestamp, tag_id, device_id, value, "
            "raw_value, quality, unit) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    r["timestamp"],
                    r["tag_id"],
                    r["device_id"],
                    r["value"],
                    r.get("raw_value"),
                    r.get("quality", "good"),
                    r.get("unit", ""),
                )
                for r in readings
            ],
        )

    def query_range(
        self,
        tag_id: str,
        start: datetime,
        end: datetime,
        device_id: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT * FROM sensor_readings "
            "WHERE tag_id = ? AND timestamp >= ? AND timestamp <= ?"
        )
        params: list[Any] = [tag_id, start, end]
        if device_id:
            sql += " AND device_id = ?"
            params.append(device_id)
        sql += " ORDER BY timestamp"
        result = self.conn.execute(sql, params).fetchall()
        cols = [
            "timestamp", "tag_id", "device_id",
            "value", "raw_value", "quality", "unit", "reading_date",
        ]
        return [dict(zip(cols, row)) for row in result]

    def downsample_1min(
        self, tag_id: str, start: datetime, end: datetime
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO downsampled_1min
            SELECT
                time_bucket(INTERVAL '1 minute', timestamp) AS window_start,
                tag_id, device_id,
                MIN(value), MAX(value), AVG(value), STDDEV(value),
                COUNT(*), FIRST(value), LAST(value)
            FROM sensor_readings
            WHERE tag_id = ? AND timestamp >= ? AND timestamp <= ?
            GROUP BY window_start, tag_id, device_id
            """,
            [tag_id, start, end],
        )

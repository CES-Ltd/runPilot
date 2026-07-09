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
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS kpi_values (
                ts TIMESTAMP NOT NULL,
                kpi VARCHAR NOT NULL,
                asset_id VARCHAR NOT NULL,
                value DOUBLE,
                win VARCHAR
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

    def insert_kpis(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        self.conn.executemany(
            "INSERT INTO kpi_values (ts, kpi, asset_id, value, win) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (r["ts"], r["kpi"], r["asset_id"], r["value"],
                 r.get("window", "1m"))
                for r in rows
            ],
        )

    def kpi_latest(
        self, asset_id: str | None = None, kpi: str | None = None
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT ts, kpi, asset_id, value, win FROM kpi_values "
            "WHERE 1=1"
        )
        params: list[Any] = []
        if asset_id:
            sql += " AND asset_id = ?"
            params.append(asset_id)
        if kpi:
            sql += " AND kpi = ?"
            params.append(kpi)
        sql += (
            " QUALIFY row_number() OVER "
            "(PARTITION BY kpi, asset_id ORDER BY ts DESC) = 1 "
            "ORDER BY asset_id, kpi"
        )
        rows = self.conn.execute(sql, params).fetchall()
        cols = ["ts", "kpi", "asset_id", "value", "window"]
        return [dict(zip(cols, r)) for r in rows]

    def kpi_range(
        self, kpi: str, asset_id: str, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT ts, value FROM kpi_values WHERE kpi = ? AND asset_id = ? "
            "AND ts >= ? AND ts <= ? ORDER BY ts",
            [kpi, asset_id, start, end],
        ).fetchall()
        return [{"ts": r[0], "value": r[1]} for r in rows]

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

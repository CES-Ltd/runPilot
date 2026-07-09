"""TimescaleDB output connector — asyncpg pool + executemany INSERT.

Works against plain PostgreSQL too: the create_hypertable() call is
best-effort, so without the timescaledb extension the target is just a
regular table. Any insert failure raises so ConnectorManager retries.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import asyncpg
import structlog

from runpilot.config.schema import TimescaleConnectorConfig
from runpilot.connectors.base import ConnectorState, OutputConnector

_log = structlog.get_logger()

# Table name is interpolated into DDL/DML (identifiers can't be
# parameterized), so it must be a strict SQL identifier.
_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_DDL = (
    "CREATE TABLE IF NOT EXISTS {table} ("
    "ts TIMESTAMPTZ NOT NULL, tag_id TEXT, device_id TEXT, "
    "value DOUBLE PRECISION, quality TEXT, unit TEXT)"
)
_HYPERTABLE = (
    "SELECT create_hypertable('{table}', 'ts', if_not_exists => TRUE)"
)
_INSERT = (
    "INSERT INTO {table} (ts, tag_id, device_id, value, quality, unit) "
    "VALUES ($1, $2, $3, $4, $5, $6)"
)


def _normalize_ts(raw: Any) -> datetime:
    """Coerce iso strings / epoch floats to tz-aware datetimes."""
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, (int, float)):
        dt = datetime.fromtimestamp(raw, tz=UTC)
    elif isinstance(raw, str):
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    else:  # missing / unrecognized
        dt = datetime.now(UTC)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


class TimescaleConnector(OutputConnector):
    def __init__(
        self, connector_id: str, config: TimescaleConnectorConfig
    ) -> None:
        super().__init__(connector_id)
        if not _TABLE_RE.match(config.table):
            raise ValueError(
                f"invalid table name {config.table!r}: must match "
                f"{_TABLE_RE.pattern}"
            )
        self._cfg = config
        self._pool: asyncpg.Pool | None = None
        self._insert = _INSERT.format(table=config.table)

    async def start(self) -> None:
        self._pool = await asyncpg.create_pool(
            self._cfg.dsn.get_secret_value(), min_size=1, max_size=4
        )
        async with self._pool.acquire() as conn:
            await conn.execute(_DDL.format(table=self._cfg.table))
            try:
                await conn.execute(
                    _HYPERTABLE.format(table=self._cfg.table)
                )
            except Exception as exc:
                _log.info(
                    "timescaledb extension unavailable; using plain table",
                    connector_id=self.connector_id,
                    table=self._cfg.table,
                    error=str(exc),
                )
        self._state = ConnectorState.RUNNING

    async def stop(self) -> None:
        if self._pool:
            await self._pool.close()
            self._pool = None
        self._state = ConnectorState.DRAINING

    def _row(self, item: dict[str, Any]) -> tuple[Any, ...]:
        try:
            value = float(item["value"])
        except (KeyError, TypeError, ValueError):
            value = None
        quality = item.get("quality")
        return (
            _normalize_ts(item.get("timestamp")),
            item.get("tag_id"),
            item.get("device_id"),
            value,
            str(quality) if quality is not None else None,
            item.get("unit"),
        )

    async def send_batch(self, batch: list[dict[str, Any]]) -> None:
        assert self._pool is not None
        rows = [self._row(item) for item in batch]
        async with self._pool.acquire() as conn:
            await conn.executemany(self._insert, rows)

    async def health(self) -> dict[str, Any]:
        return {"connector_id": self.connector_id, "state": self._state.value}

    @classmethod
    def config_schema(cls) -> dict[str, Any]:
        return TimescaleConnectorConfig.model_json_schema()

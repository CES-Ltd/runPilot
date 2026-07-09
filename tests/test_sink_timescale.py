"""TimescaleConnector tests — fake asyncpg pool, no network."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from runpilot.config.schema import TimescaleConnectorConfig
from runpilot.connectors import timescale as ts_mod
from runpilot.connectors.base import ConnectorState
from runpilot.connectors.timescale import TimescaleConnector

DSN = "postgres://u:p@localhost:5432/db"


class FakeConn:
    def __init__(self, hypertable_fails=False, executemany_fails=False):
        self.hypertable_fails = hypertable_fails
        self.executemany_fails = executemany_fails
        self.executed: list[str] = []
        self.insert_sql: str | None = None
        self.rows: list[tuple] = []

    async def execute(self, sql):
        self.executed.append(sql)
        if "create_hypertable" in sql and self.hypertable_fails:
            raise RuntimeError("function create_hypertable does not exist")

    async def executemany(self, sql, rows):
        if self.executemany_fails:
            raise ConnectionError("connection is closed")
        self.insert_sql = sql
        self.rows.extend(rows)


class FakeAcquire:
    def __init__(self, conn):
        self._conn = conn

    async def __aenter__(self):
        return self._conn

    async def __aexit__(self, *exc):
        return False


class FakePool:
    def __init__(self, conn):
        self._conn = conn
        self.closed = False

    def acquire(self):
        return FakeAcquire(self._conn)

    async def close(self):
        self.closed = True


def _connector(**cfg):
    cfg.setdefault("dsn", DSN)
    return TimescaleConnector("ts1", TimescaleConnectorConfig(**cfg))


def test_invalid_table_name_raises():
    with pytest.raises(ValueError, match="invalid table name"):
        _connector(table="readings; DROP TABLE x--")
    with pytest.raises(ValueError, match="invalid table name"):
        _connector(table="9starts_with_digit")


async def test_start_runs_ddl_and_swallows_hypertable_failure(monkeypatch):
    conn = FakeConn(hypertable_fails=True)
    pool = FakePool(conn)
    create_pool = AsyncMock(return_value=pool)
    monkeypatch.setattr(ts_mod.asyncpg, "create_pool", create_pool)

    c = _connector(table="readings")
    await c.start()

    create_pool.assert_awaited_once_with(DSN, min_size=1, max_size=4)
    assert "CREATE TABLE IF NOT EXISTS readings" in conn.executed[0]
    assert "value DOUBLE PRECISION" in conn.executed[0]
    assert "create_hypertable('readings', 'ts'" in conn.executed[1]
    assert c.state == ConnectorState.RUNNING  # failure swallowed

    await c.stop()
    assert pool.closed and c.state == ConnectorState.DRAINING


async def test_send_batch_normalizes_timestamps_and_shapes_rows():
    conn = FakeConn()
    c = _connector(table="readings")
    c._pool = FakePool(conn)

    await c.send_batch([
        {"timestamp": "2026-07-08T10:00:00Z", "tag_id": "temp",
         "device_id": "d1", "value": 21.5, "quality": "good", "unit": "C"},
        {"timestamp": 1750000000.5, "tag_id": "rpm", "value": "900"},
        {"tag_id": "flow", "value": None},  # missing ts, null value
    ])

    assert conn.insert_sql.startswith("INSERT INTO readings (ts, tag_id")
    iso_row, epoch_row, bare_row = conn.rows

    assert iso_row == (
        datetime(2026, 7, 8, 10, 0, tzinfo=UTC),
        "temp", "d1", 21.5, "good", "C",
    )
    assert epoch_row[0] == datetime.fromtimestamp(1750000000.5, tz=UTC)
    assert epoch_row[3] == 900.0  # numeric string coerced

    assert bare_row[0].tzinfo is not None
    assert abs((datetime.now(UTC) - bare_row[0]).total_seconds()) < 5
    assert bare_row[1] == "flow" and bare_row[3] is None


async def test_send_batch_raises_on_db_error():
    c = _connector()
    c._pool = FakePool(FakeConn(executemany_fails=True))
    with pytest.raises(ConnectionError, match="connection is closed"):
        await c.send_batch([{"tag_id": "t", "value": 1.0}])


def test_config_schema_lists_fields():
    props = TimescaleConnector.config_schema()["properties"]
    assert {"dsn", "table"} <= set(props)

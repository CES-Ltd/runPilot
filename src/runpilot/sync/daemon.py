"""Cloud sync daemon — delta sync, store-and-forward, backup."""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

import structlog

from runpilot.config.schema import SyncConfig
from runpilot.edge.bandwidth import BandwidthGovernor, Priority

log = structlog.get_logger()


class SyncState:
    def __init__(self, db_path: str | Path = "data/sync_state.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> None:
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS sync_cursors (
                stream TEXT PRIMARY KEY,
                last_synced_ts TEXT NOT NULL,
                last_synced_seq INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS outbound_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                stream TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at REAL NOT NULL,
                sent_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_queue_unsent
                ON outbound_queue(sent_at) WHERE sent_at IS NULL;
        """)
        self._conn.commit()

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if not self._conn:
            self.connect()
        assert self._conn is not None
        return self._conn

    def get_cursor(self, stream: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM sync_cursors WHERE stream = ?", (stream,)
        ).fetchone()
        if not row:
            return None
        return {"stream": row["stream"], "last_synced_ts": row["last_synced_ts"],
                "last_synced_seq": row["last_synced_seq"]}

    def update_cursor(self, stream: str, ts: str, seq: int = 0) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO sync_cursors "
            "(stream, last_synced_ts, last_synced_seq) "
            "VALUES (?, ?, ?)",
            (stream, ts, seq),
        )
        self.conn.commit()

    def enqueue(self, stream: str, payload: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO outbound_queue (stream, payload, created_at) VALUES (?, ?, ?)",
            (stream, json.dumps(payload), time.time()),
        )
        self.conn.commit()

    def dequeue(self, batch_size: int = 100) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT id, stream, payload, created_at FROM outbound_queue "
            "WHERE sent_at IS NULL ORDER BY id LIMIT ?",
            (batch_size,),
        ).fetchall()
        return [
            {"id": r["id"], "stream": r["stream"],
             "payload": json.loads(r["payload"]), "created_at": r["created_at"]}
            for r in rows
        ]

    def mark_sent(self, ids: list[int]) -> None:
        if not ids:
            return
        placeholders = ",".join("?" * len(ids))
        self.conn.execute(
            f"UPDATE outbound_queue SET sent_at = ? WHERE id IN ({placeholders})",  # noqa: S608
            [time.time(), *ids],
        )
        self.conn.commit()

    def queue_size(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM outbound_queue WHERE sent_at IS NULL"
        ).fetchone()[0]

    def queue_bytes(self) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(SUM(LENGTH(payload)), 0) "
            "FROM outbound_queue WHERE sent_at IS NULL"
        ).fetchone()
        return row[0]

    def purge_sent(self, older_than_s: float = 86400) -> int:
        cutoff = time.time() - older_than_s
        cur = self.conn.execute(
            "DELETE FROM outbound_queue WHERE sent_at IS NOT NULL AND sent_at < ?",
            (cutoff,),
        )
        self.conn.commit()
        return cur.rowcount


class SyncDaemon:
    def __init__(self, config: SyncConfig, state: SyncState) -> None:
        self.config = config
        self.state = state
        self._running = False
        self._governor = BandwidthGovernor(config.bandwidth_budget_bytes_hr)
        self._mqtt_client: Any = None
        self._http_client: Any = None

    async def sync_once(self) -> dict[str, Any]:
        batch = self.state.dequeue(batch_size=100)
        if not batch:
            return {"synced": 0, "queue_remaining": 0}

        sent_ids = []
        for item in batch:
            ok = await self._send(item["stream"], item["payload"])
            if ok:
                sent_ids.append(item["id"])
            else:
                break

        if sent_ids:
            self.state.mark_sent(sent_ids)

        return {
            "synced": len(sent_ids),
            "queue_remaining": self.state.queue_size(),
        }

    async def _send(self, stream: str, payload: dict[str, Any]) -> bool:
        """Ship one queue item upstream per config.transport.

        Alarms bypass the bandwidth budget (P0); everything else is
        token-bucket governed. Returns False to leave the item queued
        (store-and-forward retries next cycle).
        """
        body = json.dumps(payload).encode()
        priority = (
            Priority.P0_ALARM if stream == "alarms" else Priority.P1_AGGREGATED
        )
        if not self._governor.request(len(body), priority):
            log.warning("sync.bandwidth_deferred", stream=stream)
            return False
        try:
            if self.config.transport == "mqtt":
                client = await self._mqtt()
                await client.publish(f"runpilot/sync/{stream}", body, qos=1)
                return True
            # https: broker is a URL (or bare host → https://host/ingest)
            url = self.config.broker
            if not url.startswith("http"):
                url = f"https://{url}:{self.config.port}/ingest"
            resp = await self._http().post(
                url, content=body,
                headers={"Content-Type": "application/json",
                         "X-RunPilot-Stream": stream},
            )
            return resp.status_code < 400
        except Exception as exc:
            log.warning("sync.send_failed", stream=stream, error=str(exc))
            await self._reset_clients()
            return False

    async def _mqtt(self):
        if self._mqtt_client is None:
            import ssl

            import aiomqtt

            kwargs: dict[str, Any] = {
                "hostname": self.config.broker, "port": self.config.port,
            }
            if self.config.tls:
                kwargs["tls_context"] = ssl.create_default_context()
            self._mqtt_client = aiomqtt.Client(**kwargs)
            await self._mqtt_client.__aenter__()
        return self._mqtt_client

    def _http(self):
        if self._http_client is None:
            import httpx

            self._http_client = httpx.AsyncClient(timeout=15.0)
        return self._http_client

    async def _reset_clients(self) -> None:
        if self._mqtt_client is not None:
            try:
                await self._mqtt_client.__aexit__(None, None, None)
            except Exception:  # noqa: S110 — best-effort teardown
                pass
            self._mqtt_client = None
        if self._http_client is not None:
            try:
                await self._http_client.aclose()
            except Exception:  # noqa: S110
                pass
            self._http_client = None

    async def start(self) -> None:
        self._running = True
        log.info("sync_daemon_started")

    async def stop(self) -> None:
        self._running = False
        await self._reset_clients()
        log.info("sync_daemon_stopped")

    @property
    def running(self) -> bool:
        return self._running


def harvest_alarms(
    state: SyncState, assets_db_path: str | Path = "data/assets.db"
) -> int:
    """Enqueue alarms created since the last cursor (delta sync)."""
    path = Path(assets_db_path)
    if not path.exists():
        return 0
    cursor = state.get_cursor("alarms")
    since = cursor["last_synced_ts"] if cursor else ""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM alarms WHERE created_at > ? "
            "ORDER BY created_at LIMIT 500",
            (since,),
        ).fetchall()
    finally:
        conn.close()
    for r in rows:
        state.enqueue("alarms", dict(r))
    if rows:
        state.update_cursor("alarms", rows[-1]["created_at"])
    return len(rows)


async def _run(config_path: str) -> None:
    from runpilot.config.schema import load_config

    cfg = load_config(config_path)
    state = SyncState()
    state.connect()
    daemon = SyncDaemon(cfg.sync, state)
    await daemon.start()
    if not cfg.sync.enabled:
        log.info("sync.disabled", msg="sync.enabled=false — idling")

    bus = None
    if cfg.sync.enabled:
        # self-feeding: aggregated readings straight off the bus
        from runpilot.pipeline.bus import NATSBus

        try:
            bus = NATSBus(cfg.pipeline.nats_url)
            await bus.connect()

            async def _on_aggregated(reading: Any) -> None:
                state.enqueue("aggregated", {
                    "tag_id": reading.tag_id,
                    "device_id": reading.device_id,
                    "value": reading.value,
                    "timestamp": reading.timestamp_utc.isoformat(),
                    "quality": reading.quality.value,
                    "unit": reading.unit,
                })

            await bus.subscribe("aggregated.>", _on_aggregated)
        except Exception as exc:
            log.warning("sync.nats_unavailable", error=str(exc))
            bus = None

    try:
        while True:
            if cfg.sync.enabled:
                try:
                    harvested = harvest_alarms(state)
                    stats = await daemon.sync_once()
                    if stats["synced"] or harvested:
                        log.info("sync.cycle", harvested=harvested, **stats)
                except Exception:
                    log.exception("sync.cycle_error")
            await asyncio.sleep(cfg.sync.sync_interval_s)
    finally:
        await daemon.stop()
        if bus:
            await bus.disconnect()
        state.close()


def main() -> None:
    import os

    asyncio.run(_run(os.environ.get("RUNPILOT_CONFIG",
                                    "config/runpilot.yaml")))


if __name__ == "__main__":
    main()


class BackupManager:
    def __init__(self, backup_dir: str | Path = "data/backups") -> None:
        self.backup_dir = Path(backup_dir)
        self.backup_dir.mkdir(parents=True, exist_ok=True)

    def backup_sqlite(self, source_path: str | Path, label: str = "assets") -> Path:
        source = Path(source_path)
        if not source.exists():
            raise FileNotFoundError(f"Source DB not found: {source}")
        safe_label = re.sub(r"[^a-zA-Z0-9_-]", "_", label)
        ts = int(time.time())
        dest = self.backup_dir / f"{safe_label}_{ts}.db"
        if not dest.resolve().is_relative_to(self.backup_dir.resolve()):
            raise ValueError(f"Invalid backup label: {label!r}")
        conn = sqlite3.connect(str(source))
        backup_conn = sqlite3.connect(str(dest))
        conn.backup(backup_conn)
        backup_conn.close()
        conn.close()
        log.info("backup_created", source=str(source), dest=str(dest))
        return dest

    def list_backups(self) -> list[Path]:
        return sorted(self.backup_dir.glob("*.db"), reverse=True)

    def restore_sqlite(self, backup_path: Path, target_path: str | Path) -> None:
        if not backup_path.exists():
            raise FileNotFoundError(f"Backup not found: {backup_path}")
        target = Path(target_path)
        conn = sqlite3.connect(str(backup_path))
        restore_conn = sqlite3.connect(str(target))
        conn.backup(restore_conn)
        restore_conn.close()
        conn.close()
        log.info("backup_restored", source=str(backup_path), target=str(target))

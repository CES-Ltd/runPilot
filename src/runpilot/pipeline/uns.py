"""UNS publisher — republishes asset-bound readings as a unified-namespace
topic tree (enterprise/site/area/line/equipment/tag) through any existing
connector. The MQTT connector needs zero changes: point its topic_template
at "{uns_path}" and each item carries its own path."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import structlog

from runpilot.drivers.base import TagReading

_log = structlog.get_logger()

_SLUG = re.compile(r"[^a-z0-9]+")


def slug(name: str) -> str:
    return _SLUG.sub("-", name.lower()).strip("-")


class UNSPublisher:
    """Subscribes enriched.>, maps bound tags to asset paths, batches to a
    ConnectorManager. Unbound tags are skipped — UNS is contextualized-only."""

    def __init__(self, bus: Any, asset_db: Any, connectors: dict[str, Any],
                 config: Any) -> None:
        self._bus = bus
        self._asset_db = asset_db
        self._connectors = connectors
        self._cfg = config.uns
        self._bindings: dict[tuple[str, str], str] = {}  # (dev,tag) -> path
        self._buffer: list[dict[str, Any]] = []
        self._task: asyncio.Task[None] | None = None
        self.published_total = 0

    def reload_bindings(self) -> None:
        """Rebuild the (device, tag) -> uns_path cache from the store."""
        paths: dict[str, str] = {}
        mapping: dict[tuple[str, str], str] = {}
        for b in self._asset_db.list_bindings():
            if b.asset_id not in paths:
                chain = self._asset_db.get_path(b.asset_id)
                paths[b.asset_id] = "/".join(slug(a.name) for a in chain)
            path = paths[b.asset_id]
            if self._cfg.prefix:
                path = f"{self._cfg.prefix}/{path}"
            mapping[(b.device_id, b.tag_name)] = f"{path}/{b.tag_name}"
        self._bindings = mapping
        _log.info("uns.bindings_loaded", count=len(mapping))

    async def on_reading(self, r: TagReading) -> None:
        path = self._bindings.get((r.device_id, r.tag_id))
        if path is None:
            return
        self._buffer.append({
            "uns_path": path,
            "tag_id": r.tag_id,
            "tag_name": r.tag_id,
            "device_id": r.device_id,
            "value": r.value,
            "timestamp": r.timestamp_utc.isoformat(),
            "quality": r.quality.value,
            "unit": r.unit,
        })

    async def start(self) -> None:
        self.reload_bindings()
        await self._bus.subscribe("enriched.>", self.on_reading)
        self._task = asyncio.create_task(self._flush_loop(), name="uns-flush")
        _log.info("uns.started", connector=self._cfg.connector_id)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await self._flush()

    async def _flush(self) -> None:
        if not self._buffer:
            return
        batch, self._buffer = self._buffer, []
        mgr = self._connectors.get(self._cfg.connector_id)
        if mgr is None:
            _log.warning("uns.connector_missing", id=self._cfg.connector_id)
            return
        await mgr.push(batch)
        self.published_total += len(batch)

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(self._cfg.flush_interval_s)
            try:
                await self._flush()
            except Exception:
                _log.exception("uns.flush_error")

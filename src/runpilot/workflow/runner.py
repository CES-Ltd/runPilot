"""Workflow runner — feeds WorkflowEngines from the NATS bus.

Sources are "{device_id}.{tag_name}" → subscribes enriched.{device}.{tag}.
Readings buffer per workflow and flush through engine.execute() every
batch_window_s; output routes to connector destinations, and readings that
carry an "alarm" dict become persisted Alarm rows (deduped against the
active alarm for the same tag+message — mandatory flood protection).
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import structlog

from runpilot.config.schema import WorkflowConfig
from runpilot.db.sqlite import AssetDB
from runpilot.drivers.base import TagReading
from runpilot.pipeline.bus import NATSBus
from runpilot.workflow.engine import WorkflowEngine

_log = structlog.get_logger()

_VALID_SEVERITIES = {"critical", "high", "medium", "low", "info"}


def _service_user() -> Any:
    """Machine identity for workflow-initiated PLC writes. Admin role so
    WriteGuard's RBAC gate passes — the human gate already happened at
    deploy time (deployer needed plc_write); the kill-switches and rate
    limit still apply per write, and every attempt is audited as user 0."""
    from runpilot.config.schema import Role
    from runpilot.security.auth import User

    return User(id=0, username="workflow-runner", role=Role.admin,
                created_at="")


_SERVICE_USER = _service_user()


@dataclass
class _Slot:
    engine: WorkflowEngine
    subs: list[Any] = field(default_factory=list)
    buffer: list[dict[str, Any]] = field(default_factory=list)
    flush_task: asyncio.Task[None] | None = None
    status: dict[str, Any] = field(default_factory=lambda: {
        "running": False,
        "last_run_at": None,
        "last_error": None,
        "readings_in": 0,
        "readings_out": 0,
        "alarms_raised": 0,
        "alarms_suppressed": 0,
    })
    clear_streak: dict[str, int] = field(default_factory=dict)
    raise_times: dict[str, list[float]] = field(default_factory=dict)


class _EngineProvider:
    """Live view of deployed workflow engines, keyed by id — the resolver
    behind the run_workflow orchestration transform. Resolves against the
    runner's current slots so hot-reloaded sub-workflows are picked up."""

    def __init__(self, runner: WorkflowRunner) -> None:
        self._runner = runner

    def get(self, workflow_id: str) -> WorkflowEngine | None:
        slot = self._runner._slots.get(workflow_id)
        return slot.engine if slot else None


def _to_dict(r: TagReading) -> dict[str, Any]:
    return {
        "tag_id": r.tag_id,
        "tag_name": r.tag_id,
        "device_id": r.device_id,
        "value": r.value,
        "timestamp": r.timestamp_utc.timestamp(),
        "quality": r.quality.value,
        "unit": r.unit,
    }


class WorkflowRunner:
    def __init__(
        self,
        bus: NATSBus,
        asset_db: AssetDB,
        connectors: dict[str, Any],
        batch_window_s: float = 1.0,
        services: dict[str, Any] | None = None,
        config: Any = None,  # RunPilotConfig — needed for plc: destinations
        driver_manager: Any = None,
        write_guard: Any = None,
    ) -> None:
        self._bus = bus
        self._asset_db = asset_db
        self._connectors = connectors
        self._window = batch_window_s
        self._services = dict(services or {})
        self._config = config
        self._driver_manager = driver_manager
        self._write_guard = write_guard
        self._slots: dict[str, _Slot] = {}
        # orchestration: run_workflow transforms resolve sub-engines here
        self._services["workflows"] = _EngineProvider(self)

    async def start(self, seed: list[WorkflowConfig] | None = None) -> None:
        """Load workflows from the store; seed from config on first boot."""
        if seed and not self._asset_db.list_workflows():
            for cfg in seed:
                self._asset_db.save_workflow(cfg)
        for cfg, _ui in self._asset_db.list_workflows():
            await self._add(cfg)

    async def stop(self) -> None:
        for wf_id in list(self._slots):
            await self._remove_slot(wf_id)

    def status(self, workflow_id: str) -> dict[str, Any]:
        slot = self._slots.get(workflow_id)
        return dict(slot.status) if slot else {"running": False}

    async def reload(self, workflow_id: str) -> None:
        await self._remove_slot(workflow_id)
        found = self._asset_db.get_workflow(workflow_id)
        if found:
            await self._add(found[0])

    async def remove(self, workflow_id: str) -> None:
        await self._remove_slot(workflow_id)

    async def _add(self, cfg: WorkflowConfig) -> None:
        # disabled workflows get no slot: engine.execute() would pass raw
        # readings through unchanged and leak them to destinations
        if not cfg.enabled:
            return
        try:
            slot = _Slot(engine=WorkflowEngine(cfg, services=self._services))
        except ValueError:
            _log.exception("workflow.invalid", workflow_id=cfg.id)
            return
        for src in cfg.sources:
            device_id, _, tag = src.partition(".")
            if not tag:
                _log.warning("workflow.bad_source", workflow_id=cfg.id, source=src)
                continue
            subject = self._bus.subject("enriched", device_id, tag)
            slot.subs.append(
                await self._bus.subscribe(subject, self._on_reading(slot))
            )
        slot.flush_task = asyncio.create_task(
            self._flush_loop(cfg, slot), name=f"workflow:{cfg.id}"
        )
        slot.status["running"] = True
        self._slots[cfg.id] = slot

    async def _remove_slot(self, workflow_id: str) -> None:
        slot = self._slots.pop(workflow_id, None)
        if not slot:
            return
        if slot.flush_task:
            slot.flush_task.cancel()
            await asyncio.gather(slot.flush_task, return_exceptions=True)
        for sub in slot.subs:
            try:
                await sub.unsubscribe()
            except Exception:
                pass

    def _on_reading(self, slot: _Slot) -> Any:
        async def _cb(reading: TagReading) -> None:
            slot.buffer.append(_to_dict(reading))
            slot.status["readings_in"] += 1

        return _cb

    async def _flush_loop(self, cfg: WorkflowConfig, slot: _Slot) -> None:
        while True:
            await asyncio.sleep(self._window)
            if not slot.buffer:
                continue
            batch, slot.buffer = slot.buffer, []
            try:
                out = await slot.engine.execute(batch)
                slot.status["last_error"] = None
            except Exception as exc:  # stop_workflow policy re-raises
                slot.status["last_error"] = str(exc)
                _log.exception("workflow.execute_error", workflow_id=cfg.id)
                continue  # keep subscription; next batch retries
            slot.status["last_run_at"] = datetime.now(timezone.utc).isoformat()
            slot.status["readings_out"] += len(out)
            self._persist_alarms(cfg, slot, out)
            for dest in cfg.destinations:
                if dest.startswith("plc:"):
                    await self._write_plc(cfg, slot, dest, out)
                    continue
                mgr = self._connectors.get(dest)
                if mgr:
                    await mgr.push(out)

    async def _write_plc(
        self,
        cfg: WorkflowConfig,
        slot: _Slot,
        dest: str,
        readings: list[dict[str, Any]],
    ) -> None:
        """Write output values to a PLC tag — every gate re-checked at runtime.

        Deploy-time validation already required plc_write RBAC on the
        deployer, a writable tag, and the plc_write_from_workflows flag;
        here the kill-switches and WriteGuard rate limit apply per write.
        """
        if (
            self._config is None
            or self._driver_manager is None
            or self._write_guard is None
            or not self._config.security.plc_write_enabled
            or not self._config.security.plc_write_from_workflows
        ):
            slot.status["last_error"] = f"plc write blocked for {dest}"
            return
        target = dest.removeprefix("plc:")
        device_id, _, tag_name = target.partition(".")
        device = next(
            (d for d in self._config.devices if d.id == device_id), None
        )
        tag = next(
            (
                t
                for g in (device.poll_groups if device else [])
                for t in g.tags
                if t.name == tag_name
            ),
            None,
        )
        driver = self._driver_manager.get_driver(device_id)
        if tag is None or driver is None:
            slot.status["last_error"] = f"plc target unavailable: {target}"
            return
        for r in readings:
            value = r.get("value")
            if value is None or r.get("quality") == "bad":
                continue
            try:
                # rate-limits + audits under the workflow service identity
                self._write_guard.authorize_write(_SERVICE_USER, tag, target)
                await driver.write_tag(tag_name, value)
                slot.status["plc_writes"] = slot.status.get("plc_writes", 0) + 1
            except PermissionError:
                # rate limit hit — drop the rest of this batch, not an error
                break
            except Exception as exc:
                slot.status["last_error"] = f"plc write failed: {exc}"
                _log.exception(
                    "workflow.plc_write_error", workflow_id=cfg.id, dest=dest
                )
                break

    def _alarm_cfg(self) -> Any:
        return getattr(self._config, "alarms", None) if self._config else None

    def _auto_clear(self, slot: _Slot, readings: list[dict[str, Any]]) -> None:
        """Return-to-normal: N consecutive alarm-free batches for a tag
        clears its open alarm (hysteresis against flapping)."""
        cfg = self._alarm_cfg()
        threshold = cfg.auto_clear_batches if cfg else 3
        alarmed = {str(r.get("tag_id")) for r in readings if r.get("alarm")}
        seen = {str(r.get("tag_id")) for r in readings if r.get("tag_id")}
        for tag_id in seen:
            if tag_id in alarmed:
                slot.clear_streak[tag_id] = 0
                continue
            streak = slot.clear_streak.get(tag_id, 0) + 1
            slot.clear_streak[tag_id] = streak
            if streak < threshold:
                continue
            try:
                conn = self._asset_db.conn
                cur = conn.execute(
                    "UPDATE alarms SET state = 'cleared', cleared_at = ? "
                    "WHERE tag_id = ? AND state IN ('active', 'acknowledged')",
                    (datetime.now(timezone.utc).isoformat(), tag_id),
                )
                conn.commit()
                if cur.rowcount:
                    _log.info("workflow.alarm_auto_cleared", tag_id=tag_id)
            except Exception:
                _log.exception("workflow.auto_clear_error", tag_id=tag_id)
            slot.clear_streak[tag_id] = 0

    def _flood_capped(self, slot: _Slot, tag_id: str) -> bool:
        """Per-tag raise-rate cap (raises/min) — dedupe's second line."""
        import time as _time

        cfg = self._alarm_cfg()
        cap = cfg.flood_rate_cap_per_min if cfg else 6
        now = _time.monotonic()
        times = [t for t in slot.raise_times.get(tag_id, []) if now - t < 60]
        if len(times) >= cap:
            slot.raise_times[tag_id] = times
            slot.status["alarms_suppressed"] += 1
            return True
        times.append(now)
        slot.raise_times[tag_id] = times
        return False

    def _persist_alarms(
        self, cfg: WorkflowConfig, slot: _Slot, readings: list[dict[str, Any]]
    ) -> None:
        self._auto_clear(slot, readings)
        for r in readings:
            alarm = r.get("alarm")
            if not alarm:
                continue
            severity = alarm.get("severity", "medium")
            if severity not in _VALID_SEVERITIES:
                severity = "medium"
            message = str(alarm.get("message", "workflow alarm"))
            tag_id = str(r.get("tag_id", "unknown"))
            if self._flood_capped(slot, tag_id):
                continue
            try:
                conn = self._asset_db.conn
                # one active alarm per tag — messages embed the live value,
                # so message-based dedupe would flood
                dupe = conn.execute(
                    "SELECT 1 FROM alarms WHERE tag_id = ? "
                    "AND state = 'active' LIMIT 1",
                    (tag_id,),
                ).fetchone()
                if dupe:
                    continue
                conn.execute(
                    "INSERT INTO alarms (id, tag_id, device_id, severity, "
                    "category, message, trigger_value, threshold, state, "
                    "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(uuid.uuid4()),
                        tag_id,
                        str(r.get("device_id", "unknown")),
                        severity,
                        alarm.get("category", "process"),
                        message,
                        r.get("value"),
                        alarm.get("threshold", 0.0),
                        "active",
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
                conn.commit()
                slot.status["alarms_raised"] += 1
            except Exception:
                _log.exception("workflow.alarm_persist_error", workflow_id=cfg.id)

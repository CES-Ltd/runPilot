"""AlarmOps — escalates unacknowledged alarms per policy.

A 30 s tick finds active, unacknowledged, unescalated, unshelved alarms
older than the policy's after_min, bumps their severity, stamps
escalated_at, audits as the service user (id 0), and optionally pushes a
notification event to any configured connector (store-and-forward free).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import structlog

_log = structlog.get_logger()

_TICK_S = 30.0


class AlarmOps:
    def __init__(
        self,
        asset_db: Any,
        config: Any,
        connectors: dict[str, Any] | None = None,
        audit: Any = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._asset_db = asset_db
        self._policy = config.alarms.escalation
        self._connectors = connectors or {}
        self._audit = audit
        self._now = now_fn or (lambda: datetime.now(timezone.utc))
        self._task: asyncio.Task[None] | None = None
        self.escalated_total = 0

    async def tick(self) -> int:
        if self._policy is None:
            return 0
        now = self._now()
        cutoff = (now - timedelta(minutes=self._policy.after_min)).isoformat()
        marks = ",".join("?" * len(self._policy.severities))
        conn = self._asset_db.conn
        rows = conn.execute(
            f"SELECT * FROM alarms WHERE state = 'active' "  # noqa: S608
            f"AND acknowledged_at IS NULL AND escalated_at IS NULL "
            f"AND severity IN ({marks}) AND created_at < ? "
            f"AND (shelved_until IS NULL OR shelved_until < ?)",
            (*self._policy.severities, cutoff, now.isoformat()),
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE alarms SET severity = ?, escalated_at = ? WHERE id = ?",
                (self._policy.bump_to, now.isoformat(), row["id"]),
            )
            conn.commit()
            self.escalated_total += 1
            if self._audit:
                self._audit.log_event(
                    user_id=0,
                    action="alarm_escalated",
                    target=row["id"],
                    details={"from": row["severity"],
                             "to": self._policy.bump_to,
                             "after_min": self._policy.after_min},
                )
            _log.warning("alarm.escalated", alarm_id=row["id"],
                         tag_id=row["tag_id"], to=self._policy.bump_to)
            if self._policy.notify_connector:
                mgr = self._connectors.get(self._policy.notify_connector)
                if mgr is not None:
                    await mgr.push([{
                        "type": "alarm_escalated",
                        "alarm_id": row["id"],
                        "tag_id": row["tag_id"],
                        "device_id": row["device_id"],
                        "tag_name": row["tag_id"],
                        "severity": self._policy.bump_to,
                        "message": row["message"],
                        "escalated_at": now.isoformat(),
                    }])
        return len(rows)

    async def start(self) -> None:
        if self._policy is None:
            return
        self._task = asyncio.create_task(self._loop(), name="alarm-ops")
        _log.info("alarm_ops.started", after_min=self._policy.after_min)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(_TICK_S)
            try:
                await self.tick()
            except Exception:
                _log.exception("alarm_ops.tick_error")

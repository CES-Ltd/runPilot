"""Advisory service — bus-driven anomaly advisories, deliberately small.

Subscribes validated.>, feeds the statistical AnomalyDetector, and on a
cooldown-gated anomaly renders one LLM advisory into the existing alarms
table (severity=info) so it shows up in the normal alarms UI. Not an
autonomous agent: no tools, no loop.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from typing import Any

import structlog

from runpilot.ai.anomaly.detector import AnomalyDetector
from runpilot.ai.llm.provider import LLMService
from runpilot.drivers.base import Quality, TagReading

_log = structlog.get_logger()


class AdvisoryService:
    def __init__(
        self,
        bus: Any,
        llm: LLMService,
        asset_db: Any,
        config: Any,  # RunPilotConfig
    ) -> None:
        self._bus = bus
        self._llm = llm
        self._asset_db = asset_db
        self._config = config
        self._detector = AnomalyDetector(config.ai.anomaly)
        self._cooldown_s = config.ai.agent.advisory_cooldown_s
        self._last_advisory: dict[str, float] = {}
        self._sub: Any = None

    async def start(self) -> None:
        self._sub = await self._bus.subscribe("validated.>", self.on_reading)

    async def stop(self) -> None:
        if self._sub:
            try:
                await self._sub.unsubscribe()
            except Exception:
                pass
            self._sub = None

    async def on_reading(self, r: TagReading) -> None:
        if r.quality == Quality.BAD or not isinstance(r.value, (int, float)):
            return
        results = self._detector.detect(
            r.tag_id, float(r.value), r.timestamp_utc.timestamp()
        )
        if not any(res.is_anomaly for res in results):
            return
        now = time.monotonic()
        if now - self._last_advisory.get(r.tag_id, 0.0) < self._cooldown_s:
            return
        self._last_advisory[r.tag_id] = now
        try:
            await self._advise(r)
        except Exception:
            _log.exception("advisor.failed", tag_id=r.tag_id)

    async def _advise(self, r: TagReading) -> None:
        prompt = self._llm.render_template(
            "anomaly_explanation",
            tag_id=r.tag_id,
            equipment=r.device_id,
            value=r.value,
            unit=r.unit or "-",
            lo="?",
            hi="?",
        )
        text = await self._llm.generate(prompt)
        self._asset_db.conn.execute(
            "INSERT INTO alarms (id, tag_id, device_id, severity, category, "
            "message, trigger_value, threshold, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                str(uuid.uuid4()),
                r.tag_id,
                r.device_id,
                "info",
                "ai_advisory",
                text[:500],
                float(r.value),
                0.0,
                "active",
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._asset_db.conn.commit()
        _log.info("advisor.advisory_created", tag_id=r.tag_id)

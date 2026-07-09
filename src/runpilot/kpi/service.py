"""KPI computer — consumes enriched readings, resolves tag-class bindings,
and flushes per-asset KPIs (OEE, energy, power, Cp/Cpk, health) to DuckDB.

The tag_class bindings (asset_tag_bindings) are the contract: nothing is
computed for unbound tags. ideal_rate_per_min lives in asset metadata.
"""

from __future__ import annotations

import asyncio
import statistics
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any

import structlog

from runpilot.drivers.base import TagReading
from runpilot.kpi.pdm import HealthTracker
from runpilot.models.asset import TagClass

_log = structlog.get_logger()

_ENERGY_OVERSPEND_FACTOR = 1.3  # ponytail: constant; config knob when asked
_HEALTH_ALARM_THRESHOLD = 50.0
_ALARM_COOLDOWN_S = 600.0


class _AssetAcc:
    """Per-asset accumulator between flushes."""

    def __init__(self) -> None:
        self.run_seconds = 0.0
        self.wall_seconds = 0.0
        self.last_run_ts: float | None = None
        self.last_run_value: float | None = None
        self.counter_last: dict[str, float] = {}   # tag -> last cumulative
        self.counter_delta: dict[str, float] = {}  # class -> delta this window
        self.power_sum = 0.0
        self.power_n = 0
        self.energy_last: dict[str, float] = {}
        self.energy_delta = 0.0
        self.quality_ring: deque[float] = deque(maxlen=200)
        self.quality_params: dict[str, Any] = {}


class KPIService:
    def __init__(
        self,
        bus: Any,
        asset_db: Any,
        ts_db: Any,
        config: Any,
        llm: Any = None,
        flush_interval_s: float = 60.0,
    ) -> None:
        self._bus = bus
        self._asset_db = asset_db
        self._ts_db = ts_db
        self._config = config
        self._llm = llm
        self._flush_s = flush_interval_s
        self._bindings: dict[tuple[str, str], Any] = {}
        self._acc: dict[str, _AssetAcc] = {}
        self._health = HealthTracker(config)
        self._parents: dict[str, str | None] = {}
        self._ideal_rate: dict[str, float] = {}
        self._energy_baseline: dict[int, float] = {}  # hour-of-day -> kWh
        self._alarm_last: dict[str, float] = {}
        self._task: asyncio.Task[None] | None = None
        self.flushes_total = 0

    # ── binding / metadata caches ─────────────────────────────────────

    def reload_bindings(self) -> None:
        self._bindings = {
            (b.device_id, b.tag_name): b for b in self._asset_db.list_bindings()
        }
        self._parents.clear()
        self._ideal_rate.clear()
        for b in self._bindings.values():
            asset = self._asset_db.get_asset(b.asset_id)
            if asset is None:
                continue
            self._parents[b.asset_id] = asset.parent_id
            rate = asset.metadata.get("ideal_rate_per_min")
            if rate:
                self._ideal_rate[b.asset_id] = float(rate)
            elif asset.parent_id:
                parent = self._asset_db.get_asset(asset.parent_id)
                prate = parent.metadata.get("ideal_rate_per_min") if parent else None
                if prate:
                    self._ideal_rate[asset.parent_id] = float(prate)
            if b.tag_class == TagClass.quality_measurement and b.params:
                self._get_acc(b.asset_id).quality_params = dict(b.params)
        _log.info("kpi.bindings_loaded", count=len(self._bindings))

    def _get_acc(self, asset_id: str) -> _AssetAcc:
        if asset_id not in self._acc:
            self._acc[asset_id] = _AssetAcc()
        return self._acc[asset_id]

    # ── ingest ────────────────────────────────────────────────────────

    async def on_reading(self, r: TagReading) -> None:
        b = self._bindings.get((r.device_id, r.tag_id))
        if b is None:
            return
        try:
            value = float(r.value)
        except (TypeError, ValueError):
            return
        ts = r.timestamp_utc.timestamp()
        acc = self._get_acc(b.asset_id)
        cls = b.tag_class

        if cls == TagClass.run_state:
            if acc.last_run_ts is not None and ts > acc.last_run_ts:
                dt = min(ts - acc.last_run_ts, 60.0)
                acc.wall_seconds += dt
                if acc.last_run_value and acc.last_run_value >= 0.5:
                    acc.run_seconds += dt
            acc.last_run_ts = ts
            acc.last_run_value = value
        elif cls in (TagClass.good_count, TagClass.reject_count):
            last = acc.counter_last.get(r.tag_id)
            if last is not None:
                delta = value - last if value >= last else value  # reset
                key = cls.value
                acc.counter_delta[key] = acc.counter_delta.get(key, 0.0) + delta
            acc.counter_last[r.tag_id] = value
        elif cls == TagClass.power_kw:
            acc.power_sum += value
            acc.power_n += 1
        elif cls == TagClass.energy_kwh:
            last = acc.energy_last.get(r.tag_id)
            if last is not None and value >= last:
                acc.energy_delta += value - last
            acc.energy_last[r.tag_id] = value
        elif cls == TagClass.quality_measurement:
            acc.quality_ring.append(value)

        # numeric classes feed the health tracker
        if cls in (TagClass.vibration, TagClass.temperature, TagClass.speed,
                   TagClass.pressure, TagClass.level, TagClass.power_kw):
            self._health.observe(b.asset_id, r.tag_id, value, ts)

    # ── flush ─────────────────────────────────────────────────────────

    def _oee_rows(self, asset_id: str, acc: _AssetAcc, now) -> list[dict]:
        rows: list[dict] = []
        avail = perf = qual = None
        if acc.wall_seconds > 0:
            avail = min(1.0, acc.run_seconds / acc.wall_seconds)
        good = acc.counter_delta.get("good_count", 0.0)
        reject = acc.counter_delta.get("reject_count", 0.0)
        total = good + reject
        if total > 0:
            qual = good / total
            rate = self._ideal_rate.get(asset_id) or self._ideal_rate.get(
                self._parents.get(asset_id) or "", 0.0
            )
            if rate and acc.wall_seconds > 0:
                perf = min(1.0, total / (rate * acc.wall_seconds / 60.0))
        parts = {"oee_availability": avail, "oee_performance": perf,
                 "oee_quality": qual}
        for kpi, v in parts.items():
            if v is not None:
                rows.append({"ts": now, "kpi": kpi, "asset_id": asset_id,
                             "value": round(v, 4)})
        if all(v is not None for v in parts.values()):
            rows.append({
                "ts": now, "kpi": "oee", "asset_id": asset_id,
                "value": round(avail * perf * qual, 4),
            })
        return rows

    async def _flush(self) -> None:
        now = datetime.now(timezone.utc)
        rows: list[dict] = []
        alarms: list[dict] = []

        for asset_id, acc in self._acc.items():
            oee = self._oee_rows(asset_id, acc, now)
            rows.extend(oee)
            # roll OEE up one level to the parent (line) if any
            parent = self._parents.get(asset_id)
            if parent:
                rows.extend({**r, "asset_id": parent} for r in oee)
            if acc.power_n:
                rows.append({
                    "ts": now, "kpi": "power_avg", "asset_id": asset_id,
                    "value": round(acc.power_sum / acc.power_n, 2),
                })
            if acc.energy_delta > 0:
                rows.append({
                    "ts": now, "kpi": "energy_kwh_1h", "asset_id": asset_id,
                    "value": round(acc.energy_delta * (3600.0 / self._flush_s), 3),
                    "window": "1h_rate",
                })
                alarms.extend(self._energy_check(asset_id, acc, now))
            if len(acc.quality_ring) >= 30 and acc.quality_params.get("usl"):
                rows.extend(self._cpk_rows(asset_id, acc, now))
            # reset windowed accumulators
            acc.run_seconds = acc.wall_seconds = 0.0
            acc.counter_delta.clear()
            acc.power_sum, acc.power_n = 0.0, 0
            acc.energy_delta = 0.0

        for asset_id, health in self._health.scores().items():
            rows.append({"ts": now, "kpi": "health_score",
                         "asset_id": asset_id, "value": round(health, 1)})
            if health < _HEALTH_ALARM_THRESHOLD:
                alarms.append({
                    "tag_id": f"health:{asset_id}", "device_id": asset_id,
                    "severity": "high", "category": "health",
                    "message": f"Asset health degraded to {health:.0f}/100",
                    "threshold": _HEALTH_ALARM_THRESHOLD,
                })

        if rows:
            self._ts_db.insert_kpis(rows)
        raised_tags = set()
        for a in alarms:
            raised_tags.add(a["tag_id"])
            self._raise_alarm(a, now)
        self._clear_recovered(raised_tags, now)
        self.flushes_total += 1

    def _clear_recovered(self, raised_tags: set[str], now: datetime) -> None:
        """KPI alarms auto-clear when their condition stops recurring."""
        for tag_id in list(self._alarm_last):
            if tag_id in raised_tags:
                continue
            try:
                cur = self._asset_db.conn.execute(
                    "UPDATE alarms SET state = 'cleared', cleared_at = ? "
                    "WHERE tag_id = ? AND state IN ('active', 'acknowledged')",
                    (now.isoformat(), tag_id),
                )
                self._asset_db.conn.commit()
                if cur.rowcount:
                    _log.info("kpi.alarm_cleared", tag_id=tag_id)
            except Exception:
                _log.exception("kpi.clear_error", tag_id=tag_id)
            del self._alarm_last[tag_id]

    def _cpk_rows(self, asset_id: str, acc: _AssetAcc, now) -> list[dict]:
        usl = float(acc.quality_params["usl"])
        lsl = float(acc.quality_params.get("lsl", 0.0))
        vals = list(acc.quality_ring)
        mu = statistics.fmean(vals)
        sigma = statistics.pstdev(vals)
        if sigma == 0:
            return []
        cp = (usl - lsl) / (6 * sigma)
        cpk = min(usl - mu, mu - lsl) / (3 * sigma)
        return [
            {"ts": now, "kpi": "cp", "asset_id": asset_id, "value": round(cp, 3)},
            {"ts": now, "kpi": "cpk", "asset_id": asset_id, "value": round(cpk, 3)},
        ]

    def _energy_check(self, asset_id: str, acc: _AssetAcc, now) -> list[dict]:
        hour = now.hour
        rate = acc.energy_delta * (3600.0 / self._flush_s)
        base = self._energy_baseline.get(hour)
        if base is None:
            self._energy_baseline[hour] = rate
            return []
        # EWMA baseline update
        self._energy_baseline[hour] = 0.9 * base + 0.1 * rate
        if rate > base * _ENERGY_OVERSPEND_FACTOR:
            return [{
                "tag_id": f"energy:{asset_id}", "device_id": asset_id,
                "severity": "medium", "category": "energy",
                "message": (f"Energy overspend: {rate:.1f} kWh/h vs "
                            f"~{base:.1f} baseline for hour {hour:02d}"),
                "threshold": round(base * _ENERGY_OVERSPEND_FACTOR, 1),
            }]
        return []

    def _raise_alarm(self, a: dict, now: datetime) -> None:
        """Insert with one-active-per-tag dedupe + cooldown, mirroring the
        workflow runner's alarm hook."""
        import time as _time

        last = self._alarm_last.get(a["tag_id"], 0.0)
        if _time.monotonic() - last < _ALARM_COOLDOWN_S:
            return
        conn = self._asset_db.conn
        active = conn.execute(
            "SELECT 1 FROM alarms WHERE tag_id = ? AND state = 'active'",
            (a["tag_id"],),
        ).fetchone()
        if active:
            return
        conn.execute(
            "INSERT INTO alarms (id, tag_id, device_id, severity, category, "
            "message, trigger_value, threshold, state, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, NULL, ?, 'active', ?)",
            (uuid.uuid4().hex[:12], a["tag_id"], a["device_id"],
             a["severity"], a["category"], a["message"], a["threshold"],
             now.isoformat()),
        )
        conn.commit()
        self._alarm_last[a["tag_id"]] = _time.monotonic()
        _log.info("kpi.alarm", **{k: a[k] for k in ("tag_id", "category")})
        if self._llm is not None:
            asyncio.create_task(self._narrate(a), name="kpi-narrate")

    async def _narrate(self, a: dict) -> None:
        """Best-effort LLM 'why' appended to the audit trail via log."""
        try:
            text = await self._llm.generate(
                f"In two sentences for a plant operator: likely causes and "
                f"first checks for this event — {a['message']} "
                f"(asset {a['device_id']})."
            )
            _log.info("kpi.narration", tag_id=a["tag_id"], advice=text[:400])
        except Exception:  # noqa: S110 — narration is optional
            pass

    # ── lifecycle ────────────────────────────────────────────────────

    async def start(self) -> None:
        self.reload_bindings()
        self._load_energy_baseline()
        if self._bus is not None:
            await self._bus.subscribe("enriched.>", self.on_reading)
        self._task = asyncio.create_task(self._flush_loop(), name="kpi-flush")
        _log.info("kpi.started", bindings=len(self._bindings))

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await self._flush()

    def _load_energy_baseline(self) -> None:
        try:
            rows = self._ts_db.conn.execute(
                "SELECT EXTRACT(hour FROM ts) AS h, AVG(value) FROM kpi_values"
                " WHERE kpi = 'energy_kwh_1h' GROUP BY 1"
            ).fetchall()
            self._energy_baseline = {int(r[0]): float(r[1]) for r in rows}
        except Exception:  # noqa: S110 — cold start without history is fine
            pass

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(self._flush_s)
            try:
                await self._flush()
            except Exception:
                _log.exception("kpi.flush_error")

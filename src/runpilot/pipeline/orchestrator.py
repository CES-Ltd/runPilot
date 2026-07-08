"""Pipeline orchestrator — wires validator → enricher → aggregator via NATS subjects."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import structlog

from runpilot.pipeline.aggregator import AggregatorStage
from runpilot.pipeline.bus import NATSBus, proto_to_reading
from runpilot.pipeline.enricher import EnricherStage
from runpilot.pipeline.validator import ValidatorStage
from runpilot.proto_gen.runpilot.telemetry.v1.telemetry_pb2 import TelemetryPoint

_log = structlog.get_logger()


class PipelineOrchestrator:
    """
    Each stage subscribes raw.> / validated.> / enriched.> and publishes forward.
    Aggregator buckets are flushed on a periodic task and published to aggregated.>.
    Health heartbeats go to _sys.health.{stage_id}.
    """

    def __init__(
        self,
        bus: NATSBus,
        validator: ValidatorStage | None = None,
        enricher: EnricherStage | None = None,
        aggregator: AggregatorStage | None = None,
        flush_interval_s: float = 1.0,
        health_interval_s: float = 10.0,
    ) -> None:
        self._bus = bus
        self._validator = validator or ValidatorStage()
        self._enricher = enricher or EnricherStage()
        self._aggregator = aggregator or AggregatorStage()
        self._flush_s = flush_interval_s
        self._health_s = health_interval_s
        self._subs: list[Any] = []
        self._tasks: list[asyncio.Task[None]] = []

    async def start(self) -> None:
        for stage in (self._validator, self._enricher, self._aggregator):
            await stage.start()

        self._subs = [
            await self._bus.nc.subscribe("raw.>", cb=self._on_raw),
            await self._bus.nc.subscribe("validated.>", cb=self._on_validated),
            await self._bus.nc.subscribe("enriched.>", cb=self._on_enriched),
        ]
        self._tasks = [
            asyncio.create_task(self._flush_loop(), name="agg_flush"),
            asyncio.create_task(self._health_loop(), name="health"),
        ]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for sub in self._subs:
            await sub.unsubscribe()
        for stage in (self._validator, self._enricher, self._aggregator):
            await stage.stop()

    async def _on_raw(self, msg: Any) -> None:
        try:
            pt = TelemetryPoint()
            pt.ParseFromString(msg.data)
            reading = proto_to_reading(pt)
            out = await self._validator.process(reading)
            if out:
                await self._bus.publish_reading("validated", out)
        except Exception:
            _log.exception("pipeline.on_raw_error")

    async def _on_validated(self, msg: Any) -> None:
        try:
            pt = TelemetryPoint()
            pt.ParseFromString(msg.data)
            reading = proto_to_reading(pt)
            out = await self._enricher.process(reading)
            if out:
                await self._bus.publish_reading("enriched", out)
        except Exception:
            _log.exception("pipeline.on_validated_error")

    async def _on_enriched(self, msg: Any) -> None:
        try:
            pt = TelemetryPoint()
            pt.ParseFromString(msg.data)
            reading = proto_to_reading(pt)
            await self._aggregator.process(reading)
        except Exception:
            _log.exception("pipeline.on_enriched_error")

    async def _flush_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self._flush_s)
                points = self._aggregator.flush_windows()
                for pt in points:
                    await self._bus.publish_aggregated("aggregated", pt)
            except asyncio.CancelledError:
                raise
            except Exception:
                _log.exception("pipeline.flush_error")

    async def _health_loop(self) -> None:
        stages = (self._validator, self._enricher, self._aggregator)
        while True:
            try:
                await asyncio.sleep(self._health_s)
                for stage in stages:
                    h = await stage.health()
                    await self._bus.nc.publish(
                        f"_sys.health.{stage.stage_id}",
                        json.dumps(h).encode(),
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                _log.exception("pipeline.health_error")

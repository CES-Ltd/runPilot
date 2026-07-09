"""Composition root — wires drivers, pipeline, connectors, and API into one process.

Single process by design: DuckDB is single-process, so the API must live in
the writer's process. uvicorn owns SIGINT/SIGTERM; serve() returning is the
shutdown signal and teardown runs in the finally block, producers first.
"""

from __future__ import annotations

import asyncio

import structlog
import uvicorn

from runpilot.api.app import create_app
from runpilot.api.live import LiveFeed
from runpilot.config.schema import RunPilotConfig
from runpilot.connectors.manager import ConnectorManager
from runpilot.connectors.registry import make_connector
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.drivers.manager import DriverManager
from runpilot.pipeline.bus import NATSBus
from runpilot.pipeline.orchestrator import PipelineOrchestrator
from runpilot.pipeline.recorder import Recorder
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB
from runpilot.security.write_guard import WriteGuard
from runpilot.workflow.runner import WorkflowRunner

log = structlog.get_logger()

_NATS_CONNECT_ATTEMPTS = 30
_NATS_CONNECT_WAIT_S = 2.0


def build_connectors(config: RunPilotConfig) -> dict[str, ConnectorManager]:
    managers: dict[str, ConnectorManager] = {}
    for c in config.connectors:
        if not c.enabled:
            continue
        try:
            conn = make_connector(c)
        except (NotImplementedError, RuntimeError) as exc:
            # one bad output must not stop edge data collection; the pip
            # hint / reason lands in the logs
            log.error("connector_unavailable", id=c.id, error=str(exc))
            continue
        managers[c.id] = ConnectorManager(conn, buffer_size=c.buffer_size)
    return managers


async def _connect_bus(config: RunPilotConfig) -> NATSBus:
    bus = NATSBus(config.pipeline.nats_url)
    for attempt in range(_NATS_CONNECT_ATTEMPTS):
        try:
            await bus.connect()
            return bus
        except Exception as exc:
            log.warning("nats_connect_retry", attempt=attempt, error=str(exc))
            await asyncio.sleep(_NATS_CONNECT_WAIT_S)
    raise RuntimeError(f"Cannot reach NATS at {config.pipeline.nats_url}")


def _seed_code_modules(asset_db: AssetDB) -> None:
    """Two starter modules so the code repository is not empty on a fresh
    demo — a scaling transform and an outlier clamp."""
    from runpilot.config.schema import CodeCell, CodeModule

    asset_db.save_code_module(CodeModule(
        id="celsius-to-fahrenheit",
        name="Celsius → Fahrenheit",
        description="Convert temperature readings to °F.",
        code=(
            'def transform(readings, state):\n'
            '    for r in readings:\n'
            '        if r.get("unit") == "celsius":\n'
            '            r["value"] = round(r["value"] * 9 / 5 + 32, 2)\n'
            '            r["unit"] = "fahrenheit"\n'
            '    return readings\n'
        ),
        cells=[CodeCell(
            id="c1",
            source=(
                'def transform(readings, state):\n'
                '    for r in readings:\n'
                '        if r.get("unit") == "celsius":\n'
                '            r["value"] = round(r["value"] * 9 / 5 + 32, 2)\n'
                '            r["unit"] = "fahrenheit"\n'
                '    return readings\n'
            ),
        ), CodeCell(id="c2", source="transform([dict(r) for r in sample], {})")],
    ))
    asev = (
        'def transform(readings, state):\n'
        '    hi = state.setdefault("hi", 150.0)\n'
        '    out = []\n'
        '    for r in readings:\n'
        '        if isinstance(r.get("value"), (int, float)) and r["value"] <= hi:\n'
        '            out.append(r)\n'
        '    return out\n'
    )
    asset_db.save_code_module(CodeModule(
        id="drop-outliers",
        name="Drop outliers",
        description="Filter out readings above a threshold (state-configurable).",
        code=asev,
        cells=[CodeCell(id="c1", source=asev),
               CodeCell(id="c2", source="transform(sample, {'hi': 80})")],
    ))


def load_managed_config(config: RunPilotConfig, asset_db: AssetDB) -> None:
    """Devices/connectors/dashboards are browser-managed: seed the store
    from YAML once, then the store is the source of truth (same rule as
    workflows)."""
    if not asset_db.list_devices() and config.devices:
        for d in config.devices:
            asset_db.save_device(d)
    if not asset_db.list_connectors() and config.connectors:
        for c in config.connectors:
            asset_db.save_connector(c)
    if not asset_db.list_dashboards() and config.dashboards:
        for d in config.dashboards:
            asset_db.save_dashboard(d)
    if not asset_db.list_code_modules():
        _seed_code_modules(asset_db)
    config.devices = asset_db.list_devices()
    config.connectors = asset_db.list_connectors()

    # UI-added LLM providers overlay the YAML ones; persisted chain wins
    import json as _json

    stored = asset_db.list_llm_providers()
    if stored:
        by_id = {p.id: p for p in config.ai.llm.providers}
        for ep in stored:
            by_id[ep.id] = ep
        config.ai.llm.providers = list(by_id.values())
        for ep in stored:  # new providers join the fallback chain
            if ep.id not in config.ai.llm.chain:
                config.ai.llm.chain.append(ep.id)
    saved_chain = asset_db.get_setting("llm_chain")
    if saved_chain:
        ids = {p.id for p in config.ai.llm.providers}
        chain = [c for c in _json.loads(saved_chain) if c in ids]
        if chain:
            config.ai.llm.chain = chain + [
                c for c in config.ai.llm.chain if c not in chain
            ]


async def run(
    config: RunPilotConfig,
    api_host: str = "0.0.0.0",
    api_port: int = 8080,
) -> None:
    asset_db = AssetDB()
    asset_db.connect()
    load_managed_config(config, asset_db)
    ts_db = TimeSeriesDB()
    ts_db.connect()
    auth_db = AuthDB(session_ttl_s=config.security.session_ttl_s)
    auth_db.connect()
    audit = AuditLog(config.security.audit_log_path)
    audit.connect()

    generated = auth_db.init_default_admin()
    if generated:
        log.warning(
            "admin_password_generated",
            password=generated,
            msg="Set RUNPILOT_ADMIN_PASSWORD to avoid this. Change it now.",
        )

    bus = await _connect_bus(config)

    orchestrator = PipelineOrchestrator(
        bus, flush_interval_s=config.pipeline.batch_window_s
    )
    await orchestrator.start()

    recorder = Recorder(ts_db, flush_interval_s=config.pipeline.batch_window_s)
    await bus.subscribe("enriched.>", recorder.on_reading)
    await recorder.start()

    live = LiveFeed()
    await bus.subscribe("enriched.>", live.on_reading)

    connectors = build_connectors(config)
    for mgr in connectors.values():
        await mgr.start()

    uns = None
    if config.uns.enabled and config.uns.connector_id:
        from runpilot.pipeline.uns import UNSPublisher

        uns = UNSPublisher(bus, asset_db, connectors, config)
        await uns.start()

    llm = None
    if config.ai.enabled:
        from runpilot.ai.llm.provider import LLMService

        llm = LLMService(config.ai)
    write_guard = WriteGuard(config.security, audit)

    from runpilot.kpi import KPIService

    kpi = KPIService(bus, asset_db, ts_db, config, llm=llm)
    await kpi.start()

    from runpilot.alarms import AlarmOps

    alarm_ops = AlarmOps(asset_db, config, connectors=connectors, audit=audit)
    await alarm_ops.start()

    manager = DriverManager(config)

    runner = WorkflowRunner(
        bus,
        asset_db,
        connectors,
        batch_window_s=config.pipeline.batch_window_s,
        services={"llm": llm} if llm else {},
        config=config,
        driver_manager=manager,
        write_guard=write_guard,
    )
    await runner.start(seed=config.workflows)
    manager.add_callback(lambda r: bus.publish_reading("raw", r))
    await manager.start()

    app = create_app(
        config,
        asset_db,
        ts_db,
        auth_db,
        audit,
        live=live,
        connectors=connectors,
        driver_manager=manager,
        runner=runner,
        llm=llm,
        write_guard=write_guard,
        recorder=recorder,
        uns=uns,
        kpi_service=kpi,
    )
    advisor = None
    if config.ai.enabled and config.ai.agent.proactive_advisories and app.state.llm:
        from runpilot.ai.agent.advisor import AdvisoryService

        advisor = AdvisoryService(bus, app.state.llm, asset_db, config)
        await advisor.start()

    ingest_task = None
    if app.state.retriever is not None:
        async def _ingest() -> None:
            try:
                n = await app.state.retriever.ingest_dir(config.ai.knowledge_dir)
                log.info("rag.startup_ingest", chunks=n)
            except Exception as exc:  # e.g. [ai] extra not installed
                log.warning("rag.startup_ingest_skipped", error=str(exc))

        ingest_task = asyncio.create_task(_ingest(), name="rag-ingest")

    server = uvicorn.Server(
        uvicorn.Config(app, host=api_host, port=api_port, log_config=None)
    )

    log.info("runpilot.started", api=f"{api_host}:{api_port}",
             devices=len(config.devices), connectors=len(connectors))
    try:
        await server.serve()  # returns when uvicorn catches SIGINT/SIGTERM
    finally:
        log.info("runpilot.shutdown")
        if ingest_task:
            ingest_task.cancel()
        if advisor:
            await advisor.stop()
        await manager.stop()
        await runner.stop()
        await kpi.stop()
        await alarm_ops.stop()
        if uns:
            await uns.stop()
        await orchestrator.stop()
        await recorder.stop()
        for mgr in connectors.values():
            await mgr.stop()
        await bus.disconnect()
        for db in (asset_db, ts_db, auth_db, audit):
            db.close()

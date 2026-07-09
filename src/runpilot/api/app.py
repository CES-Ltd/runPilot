"""FastAPI application factory."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from runpilot.api.routes import (
    ai,
    alarms,
    assets,
    auth,
    code,
    dashboards,
    devices,
    drafts,
    kpi,
    plantlog,
    production,
    sensors,
    system,
    users,
    workflows,
)
from runpilot.api.routes import connectors as connectors_routes
from runpilot.security.middleware import AuthMiddleware

if TYPE_CHECKING:
    from runpilot.config.schema import RunPilotConfig
    from runpilot.db.sqlite import AssetDB
    from runpilot.db.timeseries import TimeSeriesDB
    from runpilot.security.audit import AuditLog
    from runpilot.security.auth import AuthDB

log = structlog.get_logger()


def create_app(
    config: RunPilotConfig,
    asset_db: AssetDB,
    ts_db: TimeSeriesDB,
    auth_db: AuthDB,
    audit: AuditLog,
    live: Any = None,
    connectors: dict[str, Any] | None = None,
    driver_manager: Any = None,
    runner: Any = None,
    llm: Any = None,
    write_guard: Any = None,
    recorder: Any = None,
    uns: Any = None,
    kpi_service: Any = None,
) -> FastAPI:
    app = FastAPI(title="RunPilot", version="0.1.0")

    app.state.config = config
    app.state.asset_db = asset_db
    app.state.ts_db = ts_db
    app.state.auth_db = auth_db
    app.state.audit = audit
    app.state.live = live
    app.state.connectors = connectors or {}
    app.state.driver_manager = driver_manager
    app.state.runner = runner
    app.state.recorder = recorder
    from runpilot.workflow.notebook import NotebookSessions
    app.state.nb_sessions = NotebookSessions()
    app.state.uns = uns
    app.state.kpi = kpi_service

    # AI services — all imports are light; litellm/torch load lazily on use
    app.state.llm = None
    app.state.retriever = None
    app.state.skills = None
    app.state.tool_registry = None
    app.state.pending_actions = None
    app.state.write_guard = None
    if config.ai.enabled:
        from runpilot.ai.agent.loop import PendingActions
        from runpilot.ai.agent.skills import SkillLibrary
        from runpilot.ai.agent.tools import build_registry
        from runpilot.ai.llm.provider import LLMService
        from runpilot.ai.rag.retriever import RAGRetriever
        from runpilot.security.write_guard import WriteGuard

        app.state.llm = llm or LLMService(config.ai)
        app.state.retriever = RAGRetriever(config.ai.embedding)
        app.state.skills = SkillLibrary(config.ai.knowledge_dir)
        app.state.tool_registry = build_registry()
        app.state.pending_actions = PendingActions(
            ttl_s=config.ai.agent.pending_action_ttl_s
        )
        app.state.write_guard = write_guard or WriteGuard(config.security, audit)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=(
            os.environ.get("RUNPILOT_CORS_ORIGINS", "").split(",")
            if os.environ.get("RUNPILOT_CORS_ORIGINS") else []
        ),
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
        allow_credentials=True,
    )

    if not config.security.auth_enabled:
        if not os.environ.get("RUNPILOT_DANGER_NO_AUTH"):
            raise RuntimeError(
                "auth_enabled=false requires RUNPILOT_DANGER_NO_AUTH=1 env var"
            )
        log.critical("auth_disabled", msg="ALL endpoints are unauthenticated")
    else:
        app.add_middleware(AuthMiddleware, auth_db=auth_db)

    @app.exception_handler(Exception)
    async def _global_exc(request: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled_exception", path=request.url.path, exc=str(exc))
        return JSONResponse(
            {"detail": "Internal server error"}, status_code=500
        )

    app.include_router(auth.router)
    app.include_router(sensors.router)
    app.include_router(alarms.router)
    app.include_router(assets.router)
    app.include_router(workflows.router)
    app.include_router(devices.router)
    app.include_router(connectors_routes.router)
    app.include_router(users.router)
    app.include_router(system.router)
    app.include_router(plantlog.router)
    app.include_router(dashboards.router)
    app.include_router(kpi.router)
    app.include_router(production.router)
    app.include_router(code.router)
    app.include_router(drafts.router)
    app.include_router(ai.router)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/version")
    async def version():
        from runpilot import __version__
        return {"version": __version__}

    # built frontend (vite build → api/static); absent in dev/test installs
    static_dir = Path(__file__).parent / "static"
    if static_dir.is_dir():
        from fastapi.staticfiles import StaticFiles

        app.mount("/", StaticFiles(directory=static_dir, html=True), name="ui")

    return app

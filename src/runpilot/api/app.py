"""FastAPI application factory."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from runpilot.api.routes import alarms, assets, auth, sensors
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
) -> FastAPI:
    app = FastAPI(title="RunPilot", version="0.1.0")

    app.state.config = config
    app.state.asset_db = asset_db
    app.state.ts_db = ts_db
    app.state.auth_db = auth_db
    app.state.audit = audit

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

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/version")
    async def version():
        from runpilot import __version__
        return {"version": __version__}

    return app

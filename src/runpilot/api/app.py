"""FastAPI application factory."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import FastAPI

from runpilot.api.routes import alarms, assets, auth, sensors
from runpilot.security.middleware import AuthMiddleware

if TYPE_CHECKING:
    from runpilot.config.schema import RunPilotConfig
    from runpilot.db.sqlite import AssetDB
    from runpilot.db.timeseries import TimeSeriesDB
    from runpilot.security.audit import AuditLog
    from runpilot.security.auth import AuthDB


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

    if config.security.auth_enabled:
        app.add_middleware(AuthMiddleware, auth_db=auth_db)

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

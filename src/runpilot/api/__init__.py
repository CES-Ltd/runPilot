"""RunPilot API package."""

from __future__ import annotations

import os


def create_app_from_env():
    """Dev-only ASGI factory: `uvicorn runpilot.api:create_app_from_env --factory`.

    Serves the API without drivers/NATS — live-data routes degrade to
    heartbeats/503. Production runs the API inside `runpilot start`.
    """
    from runpilot.api.app import create_app
    from runpilot.config.schema import load_config
    from runpilot.db.sqlite import AssetDB
    from runpilot.db.timeseries import TimeSeriesDB
    from runpilot.runtime import load_managed_config
    from runpilot.security.audit import AuditLog
    from runpilot.security.auth import AuthDB

    cfg = load_config(os.environ.get("RUNPILOT_CONFIG", "config/runpilot.yaml"))
    asset_db = AssetDB()
    asset_db.connect()
    load_managed_config(cfg, asset_db)  # store parity with runpilot start
    ts_db = TimeSeriesDB()
    ts_db.connect()
    auth_db = AuthDB(session_ttl_s=cfg.security.session_ttl_s)
    auth_db.connect()
    auth_db.init_default_admin()
    audit = AuditLog(cfg.security.audit_log_path)
    audit.connect()
    return create_app(cfg, asset_db, ts_db, auth_db, audit)

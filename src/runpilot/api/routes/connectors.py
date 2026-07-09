"""Connector management routes — browser-managed sinks, hot-applied."""

from __future__ import annotations

import structlog
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from runpilot.config.schema import ConnectorConfig
from runpilot.security.rbac import Permission, require_permission

log = structlog.get_logger()

router = APIRouter(prefix="/api/connectors", tags=["connectors"])


async def _apply_connector(
    request: Request, connector_id: str, cfg: ConnectorConfig | None
) -> bool:
    """Stop-and-recreate the touched connector; refresh shared config."""
    state = request.app.state
    state.config.connectors = state.asset_db.list_connectors()
    managers = getattr(state, "connectors", None)
    if managers is None:
        return False  # dev-mode API without the runtime
    old = managers.pop(connector_id, None)
    if old is not None:
        await old.stop()
    if cfg is not None and cfg.enabled:
        from runpilot.connectors.manager import ConnectorManager
        from runpilot.connectors.registry import make_connector

        try:
            conn = make_connector(cfg)
        except (NotImplementedError, RuntimeError) as exc:
            log.error("connector_unavailable", id=cfg.id, error=str(exc))
            return False
        mgr = ConnectorManager(conn, buffer_size=cfg.buffer_size)
        await mgr.start()
        managers[connector_id] = mgr
    return True


@router.get(
    "/types",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def connector_types() -> JSONResponse:
    """Per-type config schema for the UI — straight from the pydantic
    sub-config models, no hand-written duplicates."""
    from runpilot.config import schema as s

    models = {
        "mqtt": ("mqtt", s.MQTTConnectorConfig),
        "http_webhook": ("http", s.HTTPConnectorConfig),
        "kafka": ("kafka", s.KafkaConnectorConfig),
        "azure_eventhub": ("eventhub", s.EventHubConnectorConfig),
        "kinesis": ("kinesis", s.KinesisConnectorConfig),
        "azure_iot_hub": ("azure_iot", s.AzureIoTHubConnectorConfig),
        "gcp_pubsub": ("pubsub", s.GCPPubSubConnectorConfig),
        "s3": ("s3", s.S3ConnectorConfig),
        "timescale": ("timescale", s.TimescaleConnectorConfig),
        "influxdb": ("influx", s.InfluxDBConnectorConfig),
        "sparkplug_b": ("sparkplug", s.SparkplugConnectorConfig),
    }
    types = {
        name: {"key": key, "schema": model.model_json_schema()}
        for name, (key, model) in models.items()
    }
    return JSONResponse({"types": types})


@router.get(
    "",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_connectors(request: Request) -> JSONResponse:
    state = request.app.state
    managers = getattr(state, "connectors", None) or {}
    out = []
    for c in state.config.connectors:
        mgr = managers.get(c.id)
        health = await mgr.health() if mgr else None
        out.append({
            "config": c.model_dump(mode="json"),
            "health": health,
        })
    return JSONResponse({"connectors": out})


@router.put(
    "/{connector_id}",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def save_connector(request: Request, connector_id: str) -> JSONResponse:
    body = await request.json()
    try:
        cfg = ConnectorConfig.model_validate(body.get("config", body))
    except Exception as e:
        return JSONResponse({"detail": str(e)}, status_code=422)
    if cfg.id != connector_id:
        return JSONResponse(
            {"detail": "id in path and config must match"}, status_code=400
        )
    state = request.app.state
    before = next(
        (c.model_dump(mode="json") for c in state.config.connectors
         if c.id == connector_id),
        None,
    )
    state.asset_db.save_connector(cfg)
    applied = await _apply_connector(request, connector_id, cfg)
    state.audit.log_event(
        user_id=request.state.user.id,
        action="connector_save",
        target=connector_id,
        before=before,
        after=cfg.model_dump(mode="json"),
    )
    return JSONResponse(
        {"config": cfg.model_dump(mode="json"), "applied": applied}
    )


@router.delete(
    "/{connector_id}",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def delete_connector(request: Request, connector_id: str) -> JSONResponse:
    state = request.app.state
    before = next(
        (c.model_dump(mode="json") for c in state.config.connectors
         if c.id == connector_id),
        None,
    )
    if not state.asset_db.delete_connector(connector_id):
        return JSONResponse({"detail": "not found"}, status_code=404)
    applied = await _apply_connector(request, connector_id, None)
    state.audit.log_event(
        user_id=request.state.user.id,
        action="connector_delete",
        target=connector_id,
        before=before,
    )
    return JSONResponse({"detail": "deleted", "applied": applied})

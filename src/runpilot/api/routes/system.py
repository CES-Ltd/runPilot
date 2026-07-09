"""System routes — health snapshot, Prometheus metrics, backup, config I/O.

/metrics sits behind auth like everything else; point Prometheus at it with
a bearer_token in the scrape config.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import structlog
import yaml
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from runpilot.security.rbac import Permission, require_permission

log = structlog.get_logger()

router = APIRouter(tags=["system"])

_START = time.monotonic()


async def _snapshot(request: Request) -> dict:
    state = request.app.state
    dm = getattr(state, "driver_manager", None)
    devices = []
    for d in state.config.devices:
        drv = dm.get_driver(d.id) if dm else None
        devices.append({
            "id": d.id, "driver": d.driver.value, "enabled": d.enabled,
            "state": drv.state.value if drv else "not_running",
        })
    connectors = []
    for cid, mgr in (getattr(state, "connectors", None) or {}).items():
        connectors.append(await mgr.health())
    workflows = []
    runner = getattr(state, "runner", None)
    for cfg, _ui in state.asset_db.list_workflows():
        st = runner.status(cfg.id) if runner else {}
        workflows.append({"id": cfg.id, "enabled": cfg.enabled, **st})
    alarms_active = state.asset_db.conn.execute(
        "SELECT COUNT(*) FROM alarms WHERE state = 'active'"
    ).fetchone()[0]
    recorder = getattr(state, "recorder", None)
    data_dir = Path("data")
    disk = shutil.disk_usage(data_dir if data_dir.exists() else ".")
    from runpilot import __version__

    return {
        "version": __version__,
        "uptime_s": int(time.monotonic() - _START),
        "readings_recorded_total": (
            recorder.readings_total if recorder else None
        ),
        "devices": devices,
        "connectors": connectors,
        "workflows": workflows,
        "alarms_active": alarms_active,
        "disk": {"total": disk.total, "free": disk.free},
    }


@router.get(
    "/api/system",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def system_status(request: Request) -> JSONResponse:
    return JSONResponse(await _snapshot(request))


@router.get(
    "/metrics",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def metrics(request: Request) -> PlainTextResponse:
    s = await _snapshot(request)
    lines = [
        "# TYPE runpilot_uptime_seconds gauge",
        f"runpilot_uptime_seconds {s['uptime_s']}",
        "# TYPE runpilot_alarms_active gauge",
        f"runpilot_alarms_active {s['alarms_active']}",
        "# TYPE runpilot_disk_free_bytes gauge",
        f"runpilot_disk_free_bytes {s['disk']['free']}",
    ]
    if s["readings_recorded_total"] is not None:
        lines += [
            "# TYPE runpilot_readings_recorded_total counter",
            f"runpilot_readings_recorded_total {s['readings_recorded_total']}",
        ]
    lines.append("# TYPE runpilot_device_connected gauge")
    for d in s["devices"]:
        up = 1 if d["state"] == "connected" else 0
        lines.append(
            f'runpilot_device_connected{{device="{d["id"]}",'
            f'driver="{d["driver"]}"}} {up}'
        )
    for c in s["connectors"]:
        cid = c.get("connector_id", "?")
        for key in ("ring_size", "db_rows", "failures"):
            if key in c:
                lines.append(
                    f'runpilot_connector_{key}{{connector="{cid}"}} {c[key]}'
                )
    for w in s["workflows"]:
        for key in ("readings_in", "readings_out", "alarms_raised",
                    "plc_writes"):
            if w.get(key) is not None:
                lines.append(
                    f'runpilot_workflow_{key}_total'
                    f'{{workflow="{w["id"]}"}} {w[key]}'
                )
    return PlainTextResponse(
        "\n".join(lines) + "\n", media_type="text/plain; version=0.0.4"
    )


@router.post(
    "/api/system/backup",
    dependencies=[Depends(require_permission(Permission.security_settings))],
)
async def backup(request: Request) -> JSONResponse:
    from runpilot.sync.daemon import BackupManager

    mgr = BackupManager()
    state = request.app.state
    made = []
    for label, db in (
        ("assets", state.asset_db), ("auth", state.auth_db),
        ("audit", state.audit),
    ):
        try:
            made.append(str(mgr.backup_sqlite(db.db_path, label)))
        except FileNotFoundError:
            continue
    state.audit.log_event(
        user_id=request.state.user.id, action="backup_created",
        target="sqlite", details={"files": made},
    )
    return JSONResponse({"backups": made})


@router.get(
    "/api/system/config/export",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def export_config(request: Request) -> PlainTextResponse:
    """Effective config as YAML. SecretStr values export masked — secrets
    belong in env vars, not exports."""
    cfg = request.app.state.config.model_dump(mode="json")
    return PlainTextResponse(
        yaml.safe_dump(cfg, sort_keys=False), media_type="application/x-yaml"
    )


@router.post(
    "/api/system/config/import",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def import_config(request: Request) -> JSONResponse:
    """Import devices/connectors/workflows from a YAML config into the
    store and hot-apply. Other sections (security, pipeline, ai) still
    come from the boot YAML — restart to change those."""
    from runpilot.api.routes.connectors import _apply_connector
    from runpilot.api.routes.devices import _apply_devices
    from runpilot.config.schema import RunPilotConfig

    body = await request.json()
    try:
        incoming = RunPilotConfig.model_validate(
            yaml.safe_load(str(body.get("yaml", ""))) or {}
        )
    except Exception as e:
        return JSONResponse({"detail": f"invalid config: {e}"}, status_code=422)

    state = request.app.state
    for d in incoming.devices:
        state.asset_db.save_device(d)
    await _apply_devices(request)
    for c in incoming.connectors:
        state.asset_db.save_connector(c)
        await _apply_connector(request, c.id, c)
    runner = getattr(state, "runner", None)
    for w in incoming.workflows:
        state.asset_db.save_workflow(w)
        if runner:
            await runner.reload(w.id)
    state.audit.log_event(
        user_id=request.state.user.id, action="config_import",
        target="store", details={
            "devices": len(incoming.devices),
            "connectors": len(incoming.connectors),
            "workflows": len(incoming.workflows),
        },
    )
    return JSONResponse({
        "imported": {
            "devices": len(incoming.devices),
            "connectors": len(incoming.connectors),
            "workflows": len(incoming.workflows),
        }
    })

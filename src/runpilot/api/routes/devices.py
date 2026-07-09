"""Device management routes — browser-managed device config, hot-applied.

Store (SQLite) is the source of truth after first seed from YAML; every
change audits before/after and reloads the DriverManager in place.
"""

from __future__ import annotations

import asyncio
import csv
import io
from typing import Any

import structlog
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from runpilot.config.schema import DeviceConfig, TagConfig
from runpilot.drivers.registry import DRIVER_FIELD_SCHEMAS, make_driver
from runpilot.security.rbac import Permission, require_permission

log = structlog.get_logger()

router = APIRouter(prefix="/api/devices", tags=["devices"])

_TEST_TIMEOUT_S = 10.0


async def _apply_devices(request: Request) -> bool:
    """Refresh effective config from the store and hot-reload drivers."""
    state = request.app.state
    devices = state.asset_db.list_devices()
    dm = getattr(state, "driver_manager", None)
    if dm is not None:
        new_cfg = state.config.model_copy(update={"devices": devices})
        await dm.reload_config(new_cfg)
    # mutate shared config in place so runner/palette/agent see the change
    state.config.devices = devices
    return dm is not None


@router.get(
    "/schemas",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def driver_schemas() -> JSONResponse:
    return JSONResponse({"drivers": DRIVER_FIELD_SCHEMAS})


@router.get(
    "",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_devices(request: Request) -> JSONResponse:
    state = request.app.state
    dm = getattr(state, "driver_manager", None)
    out = []
    for d in state.config.devices:
        drv = dm.get_driver(d.id) if dm else None
        caps = None
        if drv is not None:
            c = drv.get_capabilities()
            caps = {"browse": c.supports_browse, "write": c.supports_write,
                    "subscription": c.supports_subscription}
        out.append({
            "config": d.model_dump(mode="json"),
            "state": drv.state.value if drv else
                     ("disabled" if not d.enabled else "not_running"),
            "capabilities": caps,
        })
    return JSONResponse({"devices": out})


@router.put(
    "/{device_id}",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def save_device(request: Request, device_id: str) -> JSONResponse:
    body = await request.json()
    try:
        cfg = DeviceConfig.model_validate(body.get("config", body))
    except Exception as e:
        return JSONResponse({"detail": str(e)}, status_code=422)
    if cfg.id != device_id:
        return JSONResponse(
            {"detail": "id in path and config must match"}, status_code=400
        )
    store = request.app.state.asset_db
    before = next(
        (d.model_dump(mode="json") for d in request.app.state.config.devices
         if d.id == device_id),
        None,
    )
    store.save_device(cfg)
    applied = await _apply_devices(request)
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="device_save",
        target=device_id,
        before=before,
        after=cfg.model_dump(mode="json"),
    )
    return JSONResponse(
        {"config": cfg.model_dump(mode="json"), "applied": applied}
    )


@router.delete(
    "/{device_id}",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def delete_device(request: Request, device_id: str) -> JSONResponse:
    store = request.app.state.asset_db
    before = next(
        (d.model_dump(mode="json") for d in request.app.state.config.devices
         if d.id == device_id),
        None,
    )
    if not store.delete_device(device_id):
        return JSONResponse({"detail": "not found"}, status_code=404)
    applied = await _apply_devices(request)
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="device_delete",
        target=device_id,
        before=before,
    )
    return JSONResponse({"detail": "deleted", "applied": applied})


@router.post(
    "/{device_id}/test",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def test_device(request: Request, device_id: str) -> JSONResponse:
    """Temp driver: connect → health_check → disconnect. Never touches the
    managed driver instance."""
    cfg = next(
        (d for d in request.app.state.config.devices if d.id == device_id),
        None,
    )
    if cfg is None:
        return JSONResponse({"detail": "not found"}, status_code=404)
    try:
        driver = make_driver(cfg)
    except (NotImplementedError, RuntimeError, ValueError) as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=200)
    try:
        await asyncio.wait_for(driver.connect(), timeout=_TEST_TIMEOUT_S)
        healthy = await asyncio.wait_for(
            driver.health_check(), timeout=_TEST_TIMEOUT_S
        )
        return JSONResponse({"ok": bool(healthy)})
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e) or type(e).__name__})
    finally:
        try:
            await asyncio.wait_for(driver.disconnect(), timeout=5.0)
        except Exception:  # noqa: S110 — best-effort cleanup
            pass


@router.post(
    "/{device_id}/browse",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def browse_device(request: Request, device_id: str) -> JSONResponse:
    """Tag discovery on browse-capable drivers (OPC-UA, EtherNet/IP)."""
    dm = getattr(request.app.state, "driver_manager", None)
    driver = dm.get_driver(device_id) if dm else None
    if driver is None:
        return JSONResponse(
            {"detail": "device not running (enable it first)"}, status_code=409
        )
    if not driver.get_capabilities().supports_browse:
        return JSONResponse(
            {"detail": "driver does not support browsing — use CSV import"},
            status_code=400,
        )
    try:
        tags = await asyncio.wait_for(driver.browse(), timeout=30.0)
        return JSONResponse({"tags": tags})
    except Exception as e:
        return JSONResponse({"detail": f"browse failed: {e}"}, status_code=502)


_CSV_COLUMNS = {"name", "address"}  # required; the rest optional


@router.post(
    "/{device_id}/tags/csv",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def import_tags_csv(request: Request, device_id: str) -> JSONResponse:
    """Bulk tag import: columns name,address[,data_type,scale_factor,
    scale_offset,unit,writable]. Appends to (or replaces) a poll group."""
    body = await request.json()
    raw = body.get("csv", "")
    group_name = body.get("poll_group", "imported")
    interval = int(body.get("interval_ms", 1000))
    replace = bool(body.get("replace", False))

    cfg = next(
        (d for d in request.app.state.config.devices if d.id == device_id),
        None,
    )
    if cfg is None:
        return JSONResponse({"detail": "not found"}, status_code=404)

    reader = csv.DictReader(io.StringIO(raw))
    if not reader.fieldnames or not _CSV_COLUMNS.issubset(
        {f.strip().lower() for f in reader.fieldnames}
    ):
        return JSONResponse(
            {"detail": "CSV needs at least columns: name,address"},
            status_code=400,
        )
    tags: list[TagConfig] = []
    errors: list[str] = []
    for i, row in enumerate(reader, start=2):
        row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        if not row.get("name") or not row.get("address"):
            continue
        spec: dict[str, Any] = {
            "name": row["name"], "address": row["address"],
        }
        if row.get("data_type"):
            spec["data_type"] = row["data_type"]
        for num in ("scale_factor", "scale_offset"):
            if row.get(num):
                spec[num] = float(row[num])
        if row.get("unit"):
            spec["unit"] = row["unit"]
        if row.get("writable"):
            spec["writable"] = row["writable"].lower() in ("true", "1", "yes")
        try:
            tags.append(TagConfig.model_validate(spec))
        except Exception as e:
            errors.append(f"line {i}: {e}")
    if errors:
        return JSONResponse(
            {"detail": "invalid rows", "errors": errors[:10]}, status_code=400
        )
    if not tags:
        return JSONResponse({"detail": "no tags in CSV"}, status_code=400)

    updated = cfg.model_copy(deep=True)
    group = next(
        (g for g in updated.poll_groups if g.name == group_name), None
    )
    if group is None:
        from runpilot.config.schema import PollGroup

        updated.poll_groups.append(
            PollGroup(name=group_name, interval_ms=interval, tags=tags)
        )
    elif replace:
        group.tags = tags
    else:
        existing = {t.name for t in group.tags}
        group.tags.extend(t for t in tags if t.name not in existing)

    store = request.app.state.asset_db
    store.save_device(updated)
    applied = await _apply_devices(request)
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="device_tags_import",
        target=device_id,
        details={"imported": len(tags), "poll_group": group_name},
    )
    return JSONResponse({
        "imported": len(tags),
        "config": updated.model_dump(mode="json"),
        "applied": applied,
    })

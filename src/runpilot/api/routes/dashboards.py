"""Dashboard routes — browser-managed tile grids, stored like workflows."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from runpilot.config.schema import DashboardConfig
from runpilot.security.rbac import Permission, require_permission

router = APIRouter(prefix="/api/dashboards", tags=["dashboards"])

_TILE_TAG_TYPES = {"value", "sparkline", "gauge"}


def _validate(cfg: DashboardConfig, request: Request) -> str | None:
    tile_ids = [t.id for t in cfg.tiles]
    if len(tile_ids) != len(set(tile_ids)):
        return "Duplicate tile ids"
    known_tags = {
        f"{d.id}.{t.name}"
        for d in request.app.state.config.devices
        for g in d.poll_groups
        for t in g.tags
    }
    for t in cfg.tiles:
        if t.type in _TILE_TAG_TYPES:
            if not t.tag:
                return f"Tile {t.id!r} ({t.type}) needs a tag"
            if t.tag not in known_tags:
                return f"Tile {t.id!r}: unknown tag {t.tag!r}"
        lay = t.layout
        if not (0 <= lay.get("x", 0) < 12 and 1 <= lay.get("w", 3) <= 12
                and lay.get("h", 2) >= 1):
            return f"Tile {t.id!r}: layout out of range (12-col grid)"
    return None


@router.get(
    "",
    dependencies=[Depends(require_permission(Permission.view_dashboard))],
)
async def list_dashboards(request: Request) -> JSONResponse:
    return JSONResponse({"dashboards": [
        d.model_dump(mode="json")
        for d in request.app.state.asset_db.list_dashboards()
    ]})


@router.get(
    "/{dashboard_id}",
    dependencies=[Depends(require_permission(Permission.view_dashboard))],
)
async def get_dashboard(request: Request, dashboard_id: str) -> JSONResponse:
    for d in request.app.state.asset_db.list_dashboards():
        if d.id == dashboard_id:
            return JSONResponse(d.model_dump(mode="json"))
    return JSONResponse({"detail": "not found"}, status_code=404)


@router.put(
    "/{dashboard_id}",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def save_dashboard(request: Request, dashboard_id: str) -> JSONResponse:
    body = await request.json()
    try:
        cfg = DashboardConfig.model_validate(body.get("config", body))
    except Exception as e:
        return JSONResponse({"detail": str(e)}, status_code=422)
    if cfg.id != dashboard_id:
        return JSONResponse(
            {"detail": "id in path and config must match"}, status_code=400
        )
    error = _validate(cfg, request)
    if error:
        return JSONResponse({"detail": error}, status_code=400)
    store = request.app.state.asset_db
    before = next(
        (d.model_dump(mode="json") for d in store.list_dashboards()
         if d.id == dashboard_id),
        None,
    )
    store.save_dashboard(cfg)
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="dashboard_save",
        target=dashboard_id,
        before=before,
        after=cfg.model_dump(mode="json"),
    )
    return JSONResponse({"config": cfg.model_dump(mode="json")})


@router.delete(
    "/{dashboard_id}",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def delete_dashboard(request: Request, dashboard_id: str) -> JSONResponse:
    store = request.app.state.asset_db
    before = next(
        (d.model_dump(mode="json") for d in store.list_dashboards()
         if d.id == dashboard_id),
        None,
    )
    if not store.delete_dashboard(dashboard_id):
        return JSONResponse({"detail": "not found"}, status_code=404)
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="dashboard_delete",
        target=dashboard_id,
        before=before,
    )
    return JSONResponse({"detail": "deleted"})

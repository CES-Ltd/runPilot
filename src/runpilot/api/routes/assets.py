"""Asset tree routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from runpilot.security.rbac import Permission, require_permission

router = APIRouter(prefix="/api/assets", tags=["assets"])


@router.get("", dependencies=[Depends(require_permission(Permission.view_data))])
async def list_assets(request: Request) -> JSONResponse:
    asset_db = request.app.state.asset_db
    assets = asset_db.list_all()
    return JSONResponse([a.model_dump() for a in assets])


@router.get(
    "/{asset_id}",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def get_asset(request: Request, asset_id: str) -> JSONResponse:
    asset_db = request.app.state.asset_db
    asset = asset_db.get_asset(asset_id)
    if not asset:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    children = asset_db.get_children(asset_id)
    return JSONResponse({
        "asset": asset.model_dump(),
        "children": [c.model_dump() for c in children],
    })


@router.get(
    "/{asset_id}/path",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def get_path(request: Request, asset_id: str) -> JSONResponse:
    asset_db = request.app.state.asset_db
    path = asset_db.get_path(asset_id)
    if not path:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    return JSONResponse([a.model_dump() for a in path])

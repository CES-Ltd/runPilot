"""Asset tree routes — ISA-95 hierarchy, tag bindings, digital twin."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from runpilot.models.asset import Asset, TagBinding, TagClass
from runpilot.security.rbac import Permission, require_permission

router = APIRouter(prefix="/api/assets", tags=["assets"])


def _known_tags(request: Request) -> set[str]:
    return {
        f"{d.id}.{t.name}"
        for d in request.app.state.config.devices
        for g in d.poll_groups
        for t in g.tags
    }


def _reload_binding_consumers(request: Request) -> None:
    """Hot-apply: KPI service / UNS publisher refresh their caches."""
    for name in ("kpi", "uns"):
        svc = getattr(request.app.state, name, None)
        if svc is not None:
            svc.reload_bindings()


@router.get("", dependencies=[Depends(require_permission(Permission.view_data))])
async def list_assets(request: Request) -> JSONResponse:
    asset_db = request.app.state.asset_db
    assets = asset_db.list_all()
    return JSONResponse([a.model_dump() for a in assets])


@router.get(
    "/bindings",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_bindings(request: Request) -> JSONResponse:
    return JSONResponse({
        "bindings": [
            b.model_dump(mode="json")
            for b in request.app.state.asset_db.list_bindings()
        ],
        "classes": [c.value for c in TagClass],
    })


@router.delete(
    "/bindings/{device_id}/{tag_name}",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def delete_binding(
    request: Request, device_id: str, tag_name: str
) -> JSONResponse:
    if not request.app.state.asset_db.delete_binding(device_id, tag_name):
        return JSONResponse({"detail": "not found"}, status_code=404)
    _reload_binding_consumers(request)
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="binding_delete",
        target=f"{device_id}.{tag_name}",
    )
    return JSONResponse({"detail": "deleted"})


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


@router.put(
    "/{asset_id}",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def save_asset(request: Request, asset_id: str) -> JSONResponse:
    body = await request.json()
    try:
        asset = Asset.model_validate(body.get("asset", body))
    except Exception as e:
        return JSONResponse({"detail": str(e)}, status_code=422)
    if asset.id != asset_id:
        return JSONResponse(
            {"detail": "id in path and asset must match"}, status_code=400
        )
    asset_db = request.app.state.asset_db
    if asset.parent_id and asset_db.get_asset(asset.parent_id) is None:
        return JSONResponse(
            {"detail": f"unknown parent {asset.parent_id!r}"}, status_code=400
        )
    before = asset_db.get_asset(asset_id)
    asset_db.create_asset(asset)  # upsert
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="asset_save",
        target=asset_id,
        before=before.model_dump() if before else None,
        after=asset.model_dump(),
    )
    return JSONResponse({"asset": asset.model_dump()})


@router.delete(
    "/{asset_id}",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def delete_asset(request: Request, asset_id: str) -> JSONResponse:
    asset_db = request.app.state.asset_db
    before = asset_db.get_asset(asset_id)
    if before is None:
        return JSONResponse({"detail": "not found"}, status_code=404)
    if asset_db.get_children(asset_id):
        return JSONResponse(
            {"detail": "asset has children — delete or reparent them first"},
            status_code=400,
        )
    asset_db.delete_asset(asset_id)
    _reload_binding_consumers(request)
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="asset_delete",
        target=asset_id,
        before=before.model_dump(),
    )
    return JSONResponse({"detail": "deleted"})


@router.put(
    "/{asset_id}/bindings",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def save_bindings(request: Request, asset_id: str) -> JSONResponse:
    """Bind one or more device tags to an asset with semantic classes."""
    body = await request.json()
    raw = body.get("bindings", [body] if body.get("tag_name") else [])
    asset_db = request.app.state.asset_db
    if asset_db.get_asset(asset_id) is None:
        return JSONResponse({"detail": "unknown asset"}, status_code=404)
    known = _known_tags(request)
    bindings: list[TagBinding] = []
    for item in raw:
        try:
            b = TagBinding.model_validate({**item, "asset_id": asset_id})
        except Exception as e:
            return JSONResponse({"detail": str(e)}, status_code=422)
        if f"{b.device_id}.{b.tag_name}" not in known:
            return JSONResponse(
                {"detail": f"unknown tag {b.device_id}.{b.tag_name}"},
                status_code=400,
            )
        bindings.append(b)
    if not bindings:
        return JSONResponse({"detail": "no bindings given"}, status_code=400)
    for b in bindings:
        asset_db.save_binding(b)
    _reload_binding_consumers(request)
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="binding_save",
        target=asset_id,
        details={"count": len(bindings)},
        after={"bindings": [b.model_dump(mode="json") for b in bindings]},
    )
    return JSONResponse({
        "bindings": [b.model_dump(mode="json") for b in bindings]
    })


@router.get(
    "/{asset_id}/twin",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def twin(request: Request, asset_id: str) -> JSONResponse:
    """Digital-twin lite: live bound values + KPIs + active alarms +
    health for one asset. History playback = the existing history API."""
    state = request.app.state
    asset = state.asset_db.get_asset(asset_id)
    if asset is None:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    bindings = state.asset_db.list_bindings(asset_id)
    live_feed = getattr(state, "live", None)
    live: dict[str, dict] = {}
    if live_feed is not None:
        for b in bindings:
            r = live_feed.last.get((b.device_id, b.tag_name))
            if r is not None:
                live[b.tag_name] = {
                    "value": r.value, "unit": r.unit,
                    "quality": r.quality.value,
                    "ts": r.timestamp_utc.isoformat(),
                    "tag_class": b.tag_class.value,
                }
    kpis = state.ts_db.kpi_latest(asset_id=asset_id)
    for v in kpis:
        v["ts"] = v["ts"].isoformat() if hasattr(v["ts"], "isoformat") else v["ts"]
    tag_ids = [b.tag_name for b in bindings] + [f"health:{asset_id}"]
    marks = ",".join("?" * len(tag_ids))
    alarms = [
        dict(r)
        for r in state.asset_db.conn.execute(
            f"SELECT * FROM alarms WHERE state != 'cleared' "  # noqa: S608
            f"AND tag_id IN ({marks}) ORDER BY created_at DESC LIMIT 20",
            tag_ids,
        ).fetchall()
    ]
    health = next((k["value"] for k in kpis if k["kpi"] == "health_score"), None)
    return JSONResponse({
        "asset": asset.model_dump(),
        "children": [c.model_dump() for c in state.asset_db.get_children(asset_id)],
        "bindings": [b.model_dump(mode="json") for b in bindings],
        "live": live,
        "kpis": kpis,
        "alarms": alarms,
        "health": health,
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

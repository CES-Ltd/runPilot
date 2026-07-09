"""Plant log — a low-friction technician forum + ticket capture.

Operators record what they saw and did against an asset in seconds; the
entries are browsable, commentable, and searchable by the AI copilot
(search_plant_log tool) so past fixes inform future ones.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from runpilot.security.rbac import Permission, check_permission, require_permission

router = APIRouter(prefix="/api/plant-log", tags=["plant-log"])

_CATEGORIES = {"issue", "fix", "note", "question"}


@router.get(
    "",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_entries(request: Request) -> JSONResponse:
    q = request.query_params
    entries = request.app.state.asset_db.list_log_entries(
        asset_id=q.get("asset_id") or None,
        status=q.get("status") or None,
        category=q.get("category") or None,
        query=q.get("q") or None,
    )
    return JSONResponse({"entries": entries})


@router.get(
    "/{entry_id}",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def get_entry(request: Request, entry_id: str) -> JSONResponse:
    entry = request.app.state.asset_db.get_log_entry(entry_id)
    if entry is None:
        return JSONResponse({"detail": "not found"}, status_code=404)
    return JSONResponse(entry)


@router.post(
    "",
    dependencies=[Depends(require_permission(Permission.acknowledge_alarm))],
)
async def create_entry(request: Request) -> JSONResponse:
    body = await request.json()
    title = str(body.get("title", "")).strip()
    if not title:
        return JSONResponse({"detail": "title required"}, status_code=400)
    category = body.get("category", "note")
    if category not in _CATEGORIES:
        return JSONResponse(
            {"detail": f"category must be one of {sorted(_CATEGORIES)}"},
            status_code=400,
        )
    store = request.app.state.asset_db
    asset_id = body.get("asset_id") or None
    if asset_id and store.get_asset(asset_id) is None:
        return JSONResponse({"detail": "unknown asset"}, status_code=400)
    tags = body.get("tags") or []
    eid = store.create_log_entry({
        "title": title, "body": str(body.get("body", "")),
        "asset_id": asset_id, "category": category,
        "tags": tags if isinstance(tags, list) else [],
        "author": request.state.user.username,
    })
    request.app.state.audit.log_event(
        user_id=request.state.user.id, action="plant_log_create",
        target=eid, details={"category": category, "asset_id": asset_id},
    )
    return JSONResponse(store.get_log_entry(eid), status_code=201)


@router.post(
    "/{entry_id}/comment",
    dependencies=[Depends(require_permission(Permission.acknowledge_alarm))],
)
async def add_comment(request: Request, entry_id: str) -> JSONResponse:
    body = await request.json()
    text = str(body.get("body", "")).strip()
    if not text:
        return JSONResponse({"detail": "comment body required"}, status_code=400)
    store = request.app.state.asset_db
    if store.get_log_entry(entry_id) is None:
        return JSONResponse({"detail": "not found"}, status_code=404)
    comment = store.add_log_comment(
        entry_id, request.state.user.username, text
    )
    return JSONResponse(comment, status_code=201)


@router.post(
    "/{entry_id}/status",
    dependencies=[Depends(require_permission(Permission.acknowledge_alarm))],
)
async def set_status(request: Request, entry_id: str) -> JSONResponse:
    body = await request.json()
    status = body.get("status")
    if status not in ("open", "resolved"):
        return JSONResponse({"detail": "status must be open|resolved"},
                            status_code=400)
    store = request.app.state.asset_db
    if not store.update_log_entry(entry_id, {"status": status}):
        return JSONResponse({"detail": "not found"}, status_code=404)
    request.app.state.audit.log_event(
        user_id=request.state.user.id, action="plant_log_status",
        target=entry_id, details={"status": status},
    )
    return JSONResponse(store.get_log_entry(entry_id))


@router.delete(
    "/{entry_id}",
    dependencies=[Depends(require_permission(Permission.acknowledge_alarm))],
)
async def delete_entry(request: Request, entry_id: str) -> JSONResponse:
    store = request.app.state.asset_db
    entry = store.get_log_entry(entry_id)
    if entry is None:
        return JSONResponse({"detail": "not found"}, status_code=404)
    # author can delete their own; engineers+ (manage_knowledge) delete any
    if (entry["author"] != request.state.user.username
            and not check_permission(request.state.user,
                                     Permission.manage_knowledge)):
        return JSONResponse(
            {"detail": "only the author or an engineer can delete this"},
            status_code=403,
        )
    store.delete_log_entry(entry_id)
    request.app.state.audit.log_event(
        user_id=request.state.user.id, action="plant_log_delete",
        target=entry_id,
    )
    return JSONResponse({"detail": "deleted"})

"""Auto-save drafts — lightweight checkpoints for in-progress workflows and
notebooks so an accidental close never loses work. Drafts are NOT validated
or deployed; they are the last-known canvas/cell state, keyed by a slug.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from runpilot.security.rbac import Permission, require_permission

router = APIRouter(prefix="/api/drafts", tags=["drafts"])

_KEY = re.compile(r"[a-z0-9][a-z0-9_.-]{0,79}")
_KINDS = {"workflow", "notebook"}
_MAX_BYTES = 512 * 1024  # a draft is a checkpoint, not a database


@router.get(
    "",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_drafts(request: Request, kind: str | None = None) -> JSONResponse:
    drafts = request.app.state.asset_db.list_drafts(kind)
    return JSONResponse({"drafts": drafts})


@router.get(
    "/{key}",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def get_draft(request: Request, key: str) -> JSONResponse:
    d = request.app.state.asset_db.get_draft(key)
    if d is None:
        return JSONResponse({"detail": "not found"}, status_code=404)
    return JSONResponse(d)


@router.put(
    "/{key}",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def save_draft(request: Request, key: str) -> JSONResponse:
    if not _KEY.fullmatch(key):
        return JSONResponse({"detail": "invalid draft key"}, status_code=400)
    body = await request.json()
    kind = str(body.get("kind", "")).strip()
    if kind not in _KINDS:
        return JSONResponse({"detail": f"kind must be one of {_KINDS}"},
                            status_code=400)
    data = body.get("data")
    if data is None:
        return JSONResponse({"detail": "data required"}, status_code=400)
    import json

    if len(json.dumps(data)) > _MAX_BYTES:
        return JSONResponse({"detail": "draft too large"}, status_code=413)
    updated = request.app.state.asset_db.save_draft(
        key, kind, str(body.get("name", ""))[:200], data
    )
    return JSONResponse({"key": key, "updated_at": updated})


@router.delete(
    "/{key}",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def delete_draft(request: Request, key: str) -> JSONResponse:
    request.app.state.asset_db.delete_draft(key)
    return JSONResponse({"detail": "deleted"})

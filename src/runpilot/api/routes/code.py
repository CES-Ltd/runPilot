"""Code repository + notebook runner.

The repository stores reusable custom-code modules (a transform body plus a
notebook scratchpad). The runner is a sandboxed Jupyter-style REPL used to
develop and test that code against real platform data before it is deployed
to a python_code workflow node — same RestrictedPython rules as deployment.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import structlog
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from runpilot.config.schema import CodeModule
from runpilot.security.rbac import Permission, require_permission
from runpilot.workflow.notebook import TRANSFORM_STUB, run_cell

log = structlog.get_logger()

router = APIRouter(prefix="/api/code", tags=["code"])

_SAMPLE = [
    {"tag_id": "motor_temp", "device_id": "line-1", "value": 72.4,
     "timestamp": 0.0, "quality": "good", "unit": "celsius"},
    {"tag_id": "motor_temp", "device_id": "line-1", "value": 86.1,
     "timestamp": 1.0, "quality": "good", "unit": "celsius"},
    {"tag_id": "vibration", "device_id": "line-1", "value": 3.2,
     "timestamp": 1.0, "quality": "good", "unit": "mm/s"},
]


@router.get(
    "/stub",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def stub() -> JSONResponse:
    return JSONResponse({"stub": TRANSFORM_STUB, "sample": _SAMPLE})


@router.get(
    "",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_modules(request: Request) -> JSONResponse:
    mods = request.app.state.asset_db.list_code_modules()
    return JSONResponse({"modules": [
        {"id": m.id, "name": m.name, "description": m.description,
         "updated_at": m.updated_at, "lines": m.code.count("\n") + 1}
        for m in mods
    ]})


@router.get(
    "/{module_id}",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def get_module(request: Request, module_id: str) -> JSONResponse:
    m = request.app.state.asset_db.get_code_module(module_id)
    if m is None:
        return JSONResponse({"detail": "not found"}, status_code=404)
    return JSONResponse(m.model_dump(mode="json"))


@router.get(
    "/{module_id}/ipynb",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def export_ipynb(request: Request, module_id: str):
    """Download a module as a standard Jupyter notebook (opens in Jupyter,
    JupyterLab, VS Code, Colab)."""
    from fastapi.responses import Response

    from runpilot.workflow.ipynb import to_ipynb

    m = request.app.state.asset_db.get_code_module(module_id)
    if m is None:
        return JSONResponse({"detail": "not found"}, status_code=404)
    nb = to_ipynb(m.cells or [], m.name)
    import json

    return Response(
        content=json.dumps(nb, indent=1),
        media_type="application/x-ipynb+json",
        headers={"Content-Disposition": f'attachment; filename="{module_id}.ipynb"'},
    )


@router.post(
    "/import",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def import_ipynb(request: Request) -> JSONResponse:
    """Parse an uploaded .ipynb into cells (not saved — the studio loads
    them for review, then Save to repository)."""
    from runpilot.workflow.ipynb import from_ipynb

    body = await request.json()
    nb = body.get("ipynb", body)
    try:
        cells = from_ipynb(nb)
    except ValueError as e:
        return JSONResponse({"detail": str(e)}, status_code=400)
    name = ""
    meta = nb.get("metadata", {}) if isinstance(nb, dict) else {}
    if isinstance(meta.get("runpilot"), dict):
        name = meta["runpilot"].get("name", "")
    return JSONResponse({"cells": cells, "name": name})


@router.put(
    "/{module_id}",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def save_module(request: Request, module_id: str) -> JSONResponse:
    import re

    body = await request.json()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", module_id):
        return JSONResponse(
            {"detail": "id must be a short lowercase slug"}, status_code=400
        )
    try:
        cfg = CodeModule.model_validate({**body.get("config", body), "id": module_id})
    except Exception as e:
        return JSONResponse({"detail": str(e)}, status_code=422)
    cfg.updated_at = datetime.now(timezone.utc).isoformat()
    store = request.app.state.asset_db
    before = store.get_code_module(module_id)
    store.save_code_module(cfg)
    request.app.state.audit.log_event(
        user_id=request.state.user.id, action="code_module_save",
        target=module_id,
        before={"name": before.name} if before else None,
        after={"name": cfg.name, "lines": cfg.code.count(chr(10)) + 1},
    )
    return JSONResponse(cfg.model_dump(mode="json"))


@router.delete(
    "/{module_id}",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def delete_module(request: Request, module_id: str) -> JSONResponse:
    store = request.app.state.asset_db
    if not store.delete_code_module(module_id):
        return JSONResponse({"detail": "not found"}, status_code=404)
    request.app.state.audit.log_event(
        user_id=request.state.user.id, action="code_module_delete",
        target=module_id,
    )
    return JSONResponse({"detail": "deleted"})


@router.post(
    "/run",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def run(request: Request) -> JSONResponse:
    """Execute one notebook cell in a persistent per-session sandbox.
    Body: {session_id, source, reset?}."""
    sessions = getattr(request.app.state, "nb_sessions", None)
    if sessions is None:
        return JSONResponse({"detail": "notebook runner unavailable"},
                            status_code=503)
    body = await request.json()
    session_id = str(body.get("session_id", "")).strip()
    if not session_id:
        return JSONResponse({"detail": "session_id required"}, status_code=400)
    source = str(body.get("source", ""))

    ts_db = request.app.state.ts_db
    live = getattr(request.app.state, "live", None)
    config = request.app.state.config

    def _history(tag_id: str, hours: float = 1.0) -> list[dict]:
        """Recent readings for a tag from the historian (list of dicts)."""
        end = datetime.now(timezone.utc)
        rows = ts_db.query_range(tag_id, end - timedelta(hours=hours), end)
        for r in rows:
            for k, v in list(r.items()):
                if hasattr(v, "isoformat"):
                    r[k] = v.isoformat()
        return rows

    def _latest(tag_id: str) -> dict | None:
        """Last live value for a tag (from the SSE feed cache), or None."""
        cache = getattr(live, "last", None) or {}
        r = cache.get(tag_id)
        if r is None:
            return None
        return {"tag_id": r.tag_id, "device_id": r.device_id,
                "value": r.value, "unit": r.unit,
                "quality": getattr(r.quality, "value", str(r.quality)),
                "timestamp": r.timestamp_utc.isoformat()}

    def _tags() -> list[str]:
        """Every configured tag id (for data-point references)."""
        return sorted({t.name for d in config.devices
                       for g in d.poll_groups for t in g.tags})

    def seed() -> dict:
        return {"sample": [dict(r) for r in _SAMPLE],
                "history": _history, "latest": _latest, "tags": _tags}

    sess = sessions.get(session_id, seed, reset=bool(body.get("reset")))
    async with sess["lock"]:
        result = await run_cell(source, sess["ns"])
    return JSONResponse(result)

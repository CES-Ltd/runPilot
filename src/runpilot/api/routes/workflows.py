"""Workflow CRUD routes — the backend of the visual workflow builder."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from runpilot.config.schema import WorkflowConfig
from runpilot.security.rbac import Permission, check_permission, require_permission
from runpilot.workflow.engine import WorkflowEngine
from runpilot.workflow.transforms import TRANSFORM_REGISTRY, TRANSFORM_SCHEMAS

router = APIRouter(tags=["workflows"])


def _runner(request: Request) -> Any:
    return getattr(request.app.state, "runner", None)


def _status(runner: Any, workflow_id: str) -> dict[str, Any]:
    return runner.status(workflow_id) if runner else {}


def _shape(cfg: WorkflowConfig, ui: dict, runner: Any) -> dict[str, Any]:
    return {
        "config": cfg.model_dump(),
        "ui": ui,
        "status": _status(runner, cfg.id),
    }


@router.get(
    "/api/workflows/transforms",  # must be declared before /{workflow_id}
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_transforms() -> JSONResponse:
    return JSONResponse({
        "transforms": [
            {"type": name, **TRANSFORM_SCHEMAS.get(name, {"label": name, "params": []})}
            for name in TRANSFORM_REGISTRY
        ]
    })


@router.get(
    "/api/workflows",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_workflows(request: Request) -> JSONResponse:
    runner = _runner(request)
    return JSONResponse([
        _shape(cfg, ui, runner)
        for cfg, ui in request.app.state.asset_db.list_workflows()
    ])


@router.get(
    "/api/workflows/{workflow_id}",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def get_workflow(request: Request, workflow_id: str) -> JSONResponse:
    found = request.app.state.asset_db.get_workflow(workflow_id)
    if not found:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    cfg, ui = found
    return JSONResponse(_shape(cfg, ui, _runner(request)))


def _validate_plc_dest(dest: str, request: Request) -> str | None:
    config = request.app.state.config
    if not config.security.plc_write_from_workflows:
        return (
            "PLC writes from workflows are disabled "
            "(security.plc_write_from_workflows)"
        )
    if not check_permission(request.state.user, Permission.plc_write):
        return f"Deploying {dest!r} requires the plc_write permission"
    target = dest.removeprefix("plc:")
    device_id, _, tag_name = target.partition(".")
    device = next((d for d in config.devices if d.id == device_id), None)
    if device is None:
        return f"Unknown device in destination {dest!r}"
    tag = next(
        (t for g in device.poll_groups for t in g.tags if t.name == tag_name),
        None,
    )
    if tag is None:
        return f"Unknown tag in destination {dest!r}"
    if not tag.writable:
        return f"Tag {target!r} is not marked writable"
    return None


def _sub_refs(config: WorkflowConfig) -> set[str]:
    return {
        t.params.get("workflow")
        for t in config.transforms
        if t.type == "run_workflow" and t.params.get("workflow")
    }


def _validate_orchestration(cfg: WorkflowConfig, request: Request) -> str | None:
    """run_workflow nodes must select an existing workflow, never
    themselves, and must not form a cycle across workflows."""
    for t in cfg.transforms:
        if t.type == "run_workflow" and not t.params.get("workflow"):
            return f"Transform {t.id!r}: select a workflow to run"
    store = request.app.state.asset_db
    graph = {c.id: _sub_refs(c) for c, _ in store.list_workflows()}
    graph[cfg.id] = _sub_refs(cfg)  # this deploy overrides the stored version
    for ref in graph[cfg.id]:
        if ref == cfg.id:
            return f"run_workflow cannot invoke its own workflow ({ref!r})"
        if ref not in graph:
            return f"run_workflow references unknown workflow {ref!r}"
    # DFS from the sub-refs; reaching cfg.id again means a cycle
    seen: set[str] = set()
    stack = list(graph[cfg.id])
    while stack:
        node = stack.pop()
        if node == cfg.id:
            return f"run_workflow would create a cycle back to {cfg.id!r}"
        if node in seen:
            continue
        seen.add(node)
        stack.extend(graph.get(node, ()))
    return None


def _validate(cfg: WorkflowConfig, request: Request) -> str | None:
    """Return an error message, or None if the workflow is deployable."""
    unknown = sorted({t.type for t in cfg.transforms} - set(TRANSFORM_REGISTRY))
    if unknown:
        return f"Unknown transform types: {', '.join(unknown)}"
    code_nodes = [t for t in cfg.transforms if t.type == "python_code"]
    if code_nodes:
        if not request.app.state.config.security.custom_code_enabled:
            return "Custom code nodes are disabled (security.custom_code_enabled)"
        from runpilot.workflow.transforms import compile_user_code

        for t in code_nodes:
            try:
                compile_user_code(t.params.get("code", "") or "pass")
            except ValueError:
                pass  # missing transform() caught at runtime; allow drafts
            except SyntaxError as e:
                return f"Transform {t.id!r}: syntax error in code: {e}"
    ids = {t.id for t in cfg.transforms}
    bad_inputs = sorted({
        i for t in cfg.transforms for i in t.inputs if i not in ids
    })
    if bad_inputs:
        return f"Transform inputs reference unknown ids: {', '.join(bad_inputs)}"
    try:
        WorkflowEngine(cfg)  # topo-sort catches cycles
    except ValueError as e:
        return str(e)
    known_dest = set(getattr(request.app.state, "connectors", {}) or {}) | {
        c.id for c in request.app.state.config.connectors
    }
    for dest in cfg.destinations:
        if dest.startswith("plc:"):
            error = _validate_plc_dest(dest, request)
            if error:
                return error
        elif dest not in known_dest:
            return f"Unknown destination: {dest}"
    return _validate_orchestration(cfg, request)


@router.put(
    "/api/workflows/{workflow_id}",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def save_workflow(request: Request, workflow_id: str) -> JSONResponse:
    body = await request.json()
    try:
        cfg = WorkflowConfig.model_validate(body.get("config") or {})
    except ValidationError as e:
        return JSONResponse({"detail": e.errors()}, status_code=422)
    if cfg.id != workflow_id:
        return JSONResponse(
            {"detail": f"Path id {workflow_id!r} != config id {cfg.id!r}"},
            status_code=400,
        )
    error = _validate(cfg, request)
    if error:
        return JSONResponse({"detail": error}, status_code=400)

    asset_db = request.app.state.asset_db
    before = asset_db.get_workflow(workflow_id)
    asset_db.save_workflow(cfg, body.get("ui") or {})
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="workflow_save",
        target=workflow_id,
        before=before[0].model_dump() if before else None,
        after=cfg.model_dump(),
    )
    runner = _runner(request)
    if runner:
        await runner.reload(workflow_id)
    return JSONResponse({
        **_shape(cfg, body.get("ui") or {}, runner),
        "deployed": runner is not None,
    })


@router.delete(
    "/api/workflows/{workflow_id}",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def delete_workflow(request: Request, workflow_id: str) -> JSONResponse:
    asset_db = request.app.state.asset_db
    before = asset_db.get_workflow(workflow_id)
    if not before:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    asset_db.delete_workflow(workflow_id)
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="workflow_delete",
        target=workflow_id,
        before=before[0].model_dump(),
    )
    runner = _runner(request)
    if runner:
        await runner.remove(workflow_id)
    return JSONResponse({"detail": "deleted"})


async def _set_enabled(
    request: Request, workflow_id: str, enabled: bool
) -> JSONResponse:
    asset_db = request.app.state.asset_db
    found = asset_db.get_workflow(workflow_id)
    if not found:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    cfg, ui = found
    before = cfg.model_dump()
    cfg.enabled = enabled
    asset_db.save_workflow(cfg, ui)
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="workflow_enable" if enabled else "workflow_disable",
        target=workflow_id,
        before=before,
        after=cfg.model_dump(),
    )
    runner = _runner(request)
    if runner:
        await runner.reload(workflow_id)
    return JSONResponse(_shape(cfg, ui, runner))


@router.post(
    "/api/workflows/{workflow_id}/enable",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def enable_workflow(request: Request, workflow_id: str) -> JSONResponse:
    return await _set_enabled(request, workflow_id, True)


@router.post(
    "/api/workflows/{workflow_id}/disable",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def disable_workflow(request: Request, workflow_id: str) -> JSONResponse:
    return await _set_enabled(request, workflow_id, False)


@router.get(
    "/api/palette",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def palette(request: Request) -> JSONResponse:
    """Node palette for the builder: devices+tags, connectors, driver state."""
    cfg = request.app.state.config
    manager = getattr(request.app.state, "driver_manager", None)
    devices = []
    for d in cfg.devices:
        driver = manager.get_driver(d.id) if manager else None
        devices.append({
            "id": d.id,
            "name": d.name,
            "driver": d.driver.value,
            "state": driver.state.value if driver else "unknown",
            "tags": [
                {
                    "name": t.name,
                    "unit": t.unit,
                    "data_type": t.data_type,
                    "writable": t.writable,
                }
                for g in d.poll_groups
                for t in g.tags
            ],
        })
    return JSONResponse({
        "devices": devices,
        "connectors": [
            {"id": c.id, "type": c.type.value, "enabled": c.enabled}
            for c in cfg.connectors
        ],
    })

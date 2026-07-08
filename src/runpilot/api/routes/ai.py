"""AI agent routes — chat (SSE), action confirmation, skills, knowledge."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse

from runpilot.ai.agent.loop import run_agent, sse_encode
from runpilot.ai.agent.tools import ToolContext, execute_action
from runpilot.security.rbac import Permission, check_permission, require_permission

router = APIRouter(prefix="/api/ai", tags=["ai"])


def _ctx(request: Request) -> ToolContext:
    state = request.app.state
    return ToolContext(
        user=request.state.user,
        asset_db=state.asset_db,
        ts_db=state.ts_db,
        audit=state.audit,
        config=state.config,
        retriever=getattr(state, "retriever", None),
        skills=getattr(state, "skills", None),
        runner=getattr(state, "runner", None),
        driver_manager=getattr(state, "driver_manager", None),
        pending=getattr(state, "pending_actions", None),
        write_guard=getattr(state, "write_guard", None),
    )


def _agent_available(request: Request) -> bool:
    return (
        getattr(request.app.state, "llm", None) is not None
        and request.app.state.config.ai.enabled
        and request.app.state.config.ai.agent.enabled
    )


@router.post(
    "/chat",
    dependencies=[Depends(require_permission(Permission.view_data))],
    response_model=None,
)
async def chat(request: Request) -> StreamingResponse | JSONResponse:
    if not _agent_available(request):
        return JSONResponse({"detail": "AI agent disabled"}, status_code=503)
    body = await request.json()
    messages = body.get("messages") or []
    if not isinstance(messages, list) or not messages:
        return JSONResponse({"detail": "messages required"}, status_code=400)
    skill = body.get("skill")
    llm = request.app.state.llm
    registry = request.app.state.tool_registry
    ctx = _ctx(request)

    async def stream():
        async for event in run_agent(llm, registry, ctx, messages, skill=skill):
            yield sse_encode(event)

    return StreamingResponse(stream(), media_type="text/event-stream")


@router.post("/actions/{action_id}/confirm")
async def confirm_action(request: Request, action_id: str) -> JSONResponse:
    pending = getattr(request.app.state, "pending_actions", None)
    registry = getattr(request.app.state, "tool_registry", None)
    if pending is None or registry is None:
        return JSONResponse({"detail": "AI agent disabled"}, status_code=503)
    user = getattr(request.state, "user", None)
    if user is None:
        return JSONResponse({"detail": "Not authenticated"}, status_code=401)

    action = pending.pop(action_id)
    if action is None:
        return JSONResponse(
            {"detail": "Unknown or expired action"}, status_code=410
        )
    if action.user_id != user.id:
        return JSONResponse(
            {"detail": "Action was proposed for a different user"},
            status_code=403,
        )
    tool = registry.get(action.tool)
    if tool is None or not check_permission(user, tool.permission):
        return JSONResponse(
            {"detail": f"Missing permission for {action.tool}"}, status_code=403
        )

    status, detail = await execute_action(action.tool, action.args, _ctx(request))
    request.app.state.audit.log_event(
        user_id=user.id,
        action="ai_action_confirmed",
        target=action.tool,
        details={"args": action.args, "result": detail, "status": status},
    )
    return JSONResponse({"detail": detail}, status_code=status)


_GENERATE_SYSTEM = """You design data workflows for RunPilot, an edge SCADA \
platform. Given a request, output ONLY a JSON object (no prose, no fences) \
matching this schema:

{{"id": "<kebab-case-id>", "name": "<human name>", "enabled": true,
  "sources": ["<device_id>.<tag_name>", ...],
  "transforms": [{{"id": "<short id>", "type": "<type>",
                   "params": {{...}}, "inputs": ["<other transform id>"]}}],
  "destinations": ["<connector id>", ...],
  "error_policy": "skip_and_log"}}

Rules:
- sources must come from AVAILABLE TAGS; destinations from AVAILABLE \
DESTINATIONS (omit destinations if none fit — alarms persist regardless).
- transforms with empty "inputs" read from all sources.
- Only use transform types from the catalog, with their documented params.
- Prefer simple chains; add threshold_check or anomaly_detect when the \
request mentions alerts/monitoring.

AVAILABLE TAGS:
{tags}

TRANSFORM CATALOG:
{transforms}

AVAILABLE DESTINATIONS:
{destinations}"""


def _generation_context(request: Request) -> dict[str, str]:
    from runpilot.workflow.transforms import TRANSFORM_SCHEMAS

    config = request.app.state.config
    tags = [
        f"- {d.id}.{t.name} ({t.data_type}"
        + (f", {t.unit}" if t.unit else "")
        + (", writable" if t.writable else "")
        + ")"
        for d in config.devices
        for g in d.poll_groups
        for t in g.tags
    ]
    transforms = [
        f"- {name}: {s['description']} | params: "
        + (", ".join(
            f"{p['name']} ({p.get('type', 'string')})" for p in s["params"]
        ) or "none")
        for name, s in TRANSFORM_SCHEMAS.items()
    ]
    dests = [f"- {c.id} ({c.type.value})" for c in config.connectors]
    if config.security.plc_write_from_workflows:
        dests += [
            f"- plc:{d.id}.{t.name} (writes to PLC tag)"
            for d in config.devices
            for g in d.poll_groups
            for t in g.tags
            if t.writable
        ]
    return {
        "tags": "\n".join(tags) or "(none configured)",
        "transforms": "\n".join(transforms),
        "destinations": "\n".join(dests) or "(none — omit destinations)",
    }


def _extract_json(text: str) -> dict:
    import json as _json

    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in response")
    return _json.loads(text[start : end + 1])


@router.post(
    "/generate-workflow",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def generate_workflow(request: Request) -> JSONResponse:
    """Prompt → draft WorkflowConfig for the canvas. Nothing is saved —
    the user reviews and deploys from the editor."""
    from runpilot.api.routes.workflows import _validate
    from runpilot.config.schema import WorkflowConfig

    llm = getattr(request.app.state, "llm", None)
    if llm is None:
        return JSONResponse({"detail": "AI agent disabled"}, status_code=503)
    body = await request.json()
    prompt = str(body.get("prompt", "")).strip()
    if not prompt:
        return JSONResponse({"detail": "prompt required"}, status_code=400)

    system = _GENERATE_SYSTEM.format(**_generation_context(request))
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]
    last_error = "unknown"
    for _ in range(2):  # one retry with validation feedback
        result = await llm.chat(messages, max_tokens=2048)
        if result.degraded:
            return JSONResponse(
                {"detail": "No LLM reachable — workflow generation needs "
                           "a cloud key or local model"},
                status_code=503,
            )
        try:
            cfg = WorkflowConfig.model_validate(_extract_json(result.content))
            error = _validate(cfg, request)
            if error:
                raise ValueError(error)
            return JSONResponse({"config": cfg.model_dump(), "ui": {}})
        except Exception as e:
            last_error = str(e)
            messages.append({"role": "assistant", "content": result.content})
            messages.append({
                "role": "user",
                "content": f"That workflow is invalid: {last_error}. "
                           "Return corrected JSON only.",
            })
    return JSONResponse(
        {"detail": f"Could not generate a valid workflow: {last_error}"},
        status_code=422,
    )


@router.get(
    "/skills",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_skills(request: Request) -> JSONResponse:
    skills = getattr(request.app.state, "skills", None)
    return JSONResponse({"skills": skills.list() if skills else []})


@router.get(
    "/knowledge",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def knowledge_status(request: Request) -> JSONResponse:
    retriever = getattr(request.app.state, "retriever", None)
    docs = sorted({
        d["metadata"].get("source", "?") for d in retriever._store
    }) if retriever else []
    return JSONResponse({
        "chunk_count": retriever.doc_count if retriever else 0,
        "documents": docs,
    })


@router.post(
    "/knowledge",
    dependencies=[Depends(require_permission(Permission.manage_knowledge))],
)
async def upload_knowledge(request: Request) -> JSONResponse:
    body = await request.json()
    filename = str(body.get("filename", ""))
    content = body.get("content")
    if not filename or not isinstance(content, str):
        return JSONResponse(
            {"detail": "filename and content required"}, status_code=400
        )
    if Path(filename).suffix not in (".md", ".txt"):
        return JSONResponse(
            {"detail": "Only .md and .txt files"}, status_code=400
        )
    root = Path(request.app.state.config.ai.knowledge_dir).resolve()
    target = (root / filename).resolve()
    if not target.is_relative_to(root):  # path traversal guard
        return JSONResponse({"detail": "Invalid filename"}, status_code=400)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)

    skills = getattr(request.app.state, "skills", None)
    ingested = 0
    if "skills" in target.relative_to(root).parts:
        if skills:
            skills.reload()
    else:
        retriever = getattr(request.app.state, "retriever", None)
        if retriever:
            try:
                ingested = await retriever.ingest(
                    content, metadata={"source": target.name}
                )
            except Exception as e:
                return JSONResponse(
                    {"detail": f"Saved but not indexed: {e}"}, status_code=200
                )
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="knowledge_upload",
        target=filename,
        details={"chunks": ingested},
    )
    return JSONResponse({"detail": "Saved", "chunks_indexed": ingested})

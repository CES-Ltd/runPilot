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

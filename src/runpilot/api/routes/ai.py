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
        live=getattr(state, "live", None),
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


@router.get(
    "/providers",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_providers(request: Request) -> JSONResponse:
    import os

    cfg = request.app.state.config.ai.llm
    stored = {
        p.id for p in request.app.state.asset_db.list_llm_providers()
    }
    return JSONResponse({
        "chain": cfg.chain,
        "providers": [
            {
                "id": p.id,
                "api_style": p.api_style,
                "model": p.model,
                "base_url": p.base_url,
                "stored": p.id in stored,
                "key_present": (
                    True if p.api_key is not None
                    else bool(os.environ.get(p.api_key_env))
                    if p.api_key_env else None
                ),
            }
            for p in cfg.providers
        ],
    })


@router.post(
    "/providers/{provider_id}/test",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def test_provider(request: Request, provider_id: str) -> JSONResponse:
    llm = getattr(request.app.state, "llm", None)
    if llm is None:
        return JSONResponse({"detail": "AI disabled"}, status_code=503)
    result = await llm.test_endpoint(provider_id)
    return JSONResponse(result, status_code=200 if result["ok"] else 502)


def _ollama_base(request: Request) -> tuple[str | None, str]:
    """(provider_id, base_url) of the first ollama-style endpoint."""
    for p in request.app.state.config.ai.llm.providers:
        if p.api_style == "ollama" or (
            p.api_style == "litellm" and p.model.startswith("ollama/")
        ):
            return p.id, (p.base_url or "http://localhost:11434")
    return None, "http://localhost:11434"


@router.get(
    "/ollama/models",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def ollama_models(request: Request) -> JSONResponse:
    """Installed models from the local Ollama API — feeds the selector."""
    import httpx

    provider_id, base = _ollama_base(request)
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{base}/api/tags")
            resp.raise_for_status()
            models = [m["name"] for m in resp.json().get("models", [])]
    except Exception as exc:
        return JSONResponse(
            {"detail": f"Ollama unreachable at {base}: {exc}"},
            status_code=502,
        )
    return JSONResponse({
        "provider_id": provider_id, "base_url": base, "models": models,
    })


def _stored_provider_ids(request: Request) -> set[str]:
    return {p.id for p in request.app.state.asset_db.list_llm_providers()}


@router.post(
    "/providers/{provider_id}/model",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def set_provider_model(request: Request, provider_id: str) -> JSONResponse:
    """Switch a provider's model (e.g. pick an Ollama model, or set the
    default model on a UI-added provider). Optionally promote it to the
    front of the fallback chain. Persists for store-backed providers;
    YAML-defined ones revert on restart."""
    import json as _json

    body = await request.json()
    model = str(body.get("model", "")).strip()
    if not model:
        return JSONResponse({"detail": "model required"}, status_code=400)
    cfg = request.app.state.config.ai.llm
    ep = next((p for p in cfg.providers if p.id == provider_id), None)
    if ep is None:
        return JSONResponse({"detail": "unknown provider"}, status_code=404)
    before = ep.model
    ep.model = model
    if body.get("make_primary"):
        cfg.chain = [provider_id] + [c for c in cfg.chain if c != provider_id]
    store = request.app.state.asset_db
    persisted = provider_id in _stored_provider_ids(request)
    if persisted:
        store.save_llm_provider(ep)
    store.set_setting("llm_chain", _json.dumps(cfg.chain))
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="llm_model_change",
        target=provider_id,
        before={"model": before},
        after={"model": model, "chain": cfg.chain},
    )
    return JSONResponse({
        "provider_id": provider_id, "model": model, "chain": cfg.chain,
        "persisted": persisted,
    })


@router.post(
    "/providers",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def add_provider(request: Request) -> JSONResponse:
    """Add/update an online LLM endpoint from the settings UI. The key is
    stored in the local store (0600) — never returned by any API and
    masked in config exports (SecretStr)."""
    import json as _json
    import re

    from runpilot.config.schema import LLMProviderEndpoint

    body = await request.json()
    pid = str(body.get("id", "")).strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", pid):
        return JSONResponse(
            {"detail": "id must be a short lowercase slug"}, status_code=400
        )
    spec = {
        "id": pid,
        "api_style": body.get("api_style"),
        "model": str(body.get("model") or "").strip() or "unset",
        "base_url": (str(body.get("base_url") or "").strip() or None),
        "api_version": (str(body.get("api_version") or "").strip() or None),
    }
    if str(body.get("api_key") or "").strip():
        spec["api_key"] = str(body["api_key"]).strip()
    try:
        ep = LLMProviderEndpoint.model_validate(spec)
    except Exception as e:
        return JSONResponse({"detail": str(e)}, status_code=422)

    cfg = request.app.state.config.ai.llm
    store = request.app.state.asset_db
    existing = next((p for p in cfg.providers if p.id == pid), None)
    if existing is not None and pid not in _stored_provider_ids(request):
        return JSONResponse(
            {"detail": f"{pid!r} is defined in the config file — pick "
                       "another id"},
            status_code=400,
        )
    if ep.api_key is None and existing is not None:
        ep.api_key = existing.api_key  # keep the stored key on re-save
    store.save_llm_provider(ep)
    if existing is not None:
        cfg.providers[cfg.providers.index(existing)] = ep
    else:
        cfg.providers.append(ep)
    if pid not in cfg.chain:
        cfg.chain.append(pid)
    store.set_setting("llm_chain", _json.dumps(cfg.chain))
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="llm_provider_save",
        target=pid,
        after={"api_style": ep.api_style, "base_url": ep.base_url,
               "model": ep.model, "key_present": ep.api_key is not None},
    )
    return JSONResponse({
        "id": pid, "api_style": ep.api_style, "model": ep.model,
        "base_url": ep.base_url, "chain": cfg.chain,
    }, status_code=201)


@router.delete(
    "/providers/{provider_id}",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def delete_provider(request: Request, provider_id: str) -> JSONResponse:
    import json as _json

    cfg = request.app.state.config.ai.llm
    store = request.app.state.asset_db
    if provider_id not in _stored_provider_ids(request):
        return JSONResponse(
            {"detail": "not a settings-added provider (defined in the "
                       "config file or unknown)"},
            status_code=400,
        )
    store.delete_llm_provider(provider_id)
    cfg.providers = [p for p in cfg.providers if p.id != provider_id]
    cfg.chain = [c for c in cfg.chain if c != provider_id]
    if not cfg.chain and cfg.providers:  # never leave an empty chain
        cfg.chain = [cfg.providers[0].id]
    store.set_setting("llm_chain", _json.dumps(cfg.chain))
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="llm_provider_delete",
        target=provider_id,
    )
    return JSONResponse({"detail": "deleted", "chain": cfg.chain})


@router.get(
    "/providers/{provider_id}/models",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def provider_models(request: Request, provider_id: str) -> JSONResponse:
    """List models from the provider's own API (openai/anthropic/ollama
    styles) so the UI can offer a selector after save."""
    import httpx

    ep = next(
        (p for p in request.app.state.config.ai.llm.providers
         if p.id == provider_id),
        None,
    )
    if ep is None:
        return JSONResponse({"detail": "unknown provider"}, status_code=404)

    import os

    key = (
        ep.api_key.get_secret_value() if ep.api_key is not None
        else os.environ.get(ep.api_key_env or "", "")
    )
    if ep.api_style == "ollama":
        base = ep.base_url or "http://localhost:11434"
        url, headers = f"{base.rstrip('/')}/api/tags", {}
    elif ep.api_style == "openai":
        base = (ep.base_url or "https://api.openai.com/v1").rstrip("/")
        url, headers = f"{base}/models", {"Authorization": f"Bearer {key}"}
    elif ep.api_style == "anthropic":
        base = (ep.base_url or "https://api.anthropic.com").rstrip("/")
        url = f"{base}/v1/models"
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    else:  # azure/litellm: deployment names aren't listable generically
        return JSONResponse({"models": [], "note": "enter the model manually"})
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            payload = resp.json()
    except Exception as exc:
        return JSONResponse(
            {"detail": f"model list failed: {exc}"}, status_code=502
        )
    if ep.api_style == "ollama":
        models = [m["name"] for m in payload.get("models", [])]
    else:
        models = [m.get("id", "") for m in payload.get("data", []) if m.get("id")]
    return JSONResponse({"models": sorted(models)})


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


_CODE_SYSTEM = """You write Python for RunPilot python_code workflow nodes.

CONTRACT — output ONLY Python code (no markdown fences, no prose) defining:
    def transform(readings, state):
        ...
        return readings

- readings: list[dict] with keys tag_id, device_id, value, timestamp
  (unix seconds float), quality ("good"/"uncertain"/"bad"), unit.
- state: dict persisted across batches — use for counters, buffers, etc.
- Must return list[dict]. Attach an alarm by setting
  r["alarm"] = {{"severity": "high", "message": "...", "threshold": 0.0}}.
- Allowed imports ONLY: math, statistics, json, datetime, time, re,
  collections, itertools, functools. No file, network, or OS access.

For "expression" nodes instead output a single safe expression using the
names: value, tag_id, device_id, timestamp, quality, unit.

USER'S TAGS:
{tags}"""


@router.post(
    "/generate-code",
    dependencies=[Depends(require_permission(Permission.manage_workflows))],
)
async def generate_code(request: Request) -> JSONResponse:
    """Instruction → code for a python_code/expression node param.
    Compile-checked server-side; nothing executes until the user deploys."""
    llm = getattr(request.app.state, "llm", None)
    if llm is None:
        return JSONResponse({"detail": "AI agent disabled"}, status_code=503)
    body = await request.json()
    instruction = str(body.get("instruction", "")).strip()
    if not instruction:
        return JSONResponse({"detail": "instruction required"}, status_code=400)
    node_type = body.get("node_type", "python_code")
    current = str(body.get("current_code", "")).strip()

    system = _CODE_SYSTEM.format(tags=_generation_context(request)["tags"])
    user = instruction
    if current:
        user += f"\n\nCurrent code to modify:\n{current}"
    if node_type == "expression":
        user += "\n\n(Target is an expression node — output one expression.)"
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]

    last_error = "unknown"
    for _ in range(2):  # one retry with the compile error
        result = await llm.chat(messages, max_tokens=1500)
        if result.degraded:
            return JSONResponse(
                {"detail": "No LLM reachable — code generation needs a "
                           "configured provider"},
                status_code=503,
            )
        code = result.content.strip()
        if code.startswith("```"):
            code = code.strip("`")
            code = code.split("\n", 1)[1] if "\n" in code else code
            code = code.rsplit("```", 1)[0] if "```" in code else code
        if node_type != "python_code":
            return JSONResponse({"code": code.strip()})
        try:
            from runpilot.workflow.transforms import compile_user_code

            compile_user_code(code)
            return JSONResponse({"code": code})
        except Exception as e:
            last_error = str(e)
            messages.append({"role": "assistant", "content": result.content})
            messages.append({
                "role": "user",
                "content": f"That code failed to compile: {last_error}. "
                           "Return corrected Python only.",
            })
    return JSONResponse(
        {"detail": f"Could not generate valid code: {last_error}"},
        status_code=422,
    )


_SUGGEST_TAGS_SYSTEM = """You clean up raw industrial PLC tag lists.

Given raw tag addresses/names (from a PLC browse, CSV export, or manual
dump), return ONLY a JSON array where each element is:
{"address": "<original address, unchanged>",
 "name": "<clean snake_case name, e.g. motor_temp>",
 "unit": "<SI unit if inferable, else empty string>",
 "description": "<one short sentence>"}

Infer meaning from naming conventions (e.g. TT101 = temperature transmitter,
N7:0 = integer file, DB100.DBW4 = data block word). Keep every input row.
Do not invent addresses."""


@router.post(
    "/suggest-tags",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def suggest_tags(request: Request) -> JSONResponse:
    """Raw tag dump → LLM-cleaned names/units/descriptions. Review in the
    tag editor before saving — nothing is applied here."""
    import json as _json

    llm = getattr(request.app.state, "llm", None)
    if llm is None:
        return JSONResponse({"detail": "AI agent disabled"}, status_code=503)
    body = await request.json()
    raw = body.get("tags") or body.get("csv") or ""
    if isinstance(raw, list):
        raw = _json.dumps(raw)
    raw = str(raw).strip()
    if not raw:
        return JSONResponse({"detail": "tags or csv required"}, status_code=400)
    context = str(body.get("context", "")).strip()

    user = f"Raw tags:\n{raw[:8000]}"
    if context:
        user = f"Plant context: {context}\n\n{user}"
    result = await llm.chat(
        [
            {"role": "system", "content": _SUGGEST_TAGS_SYSTEM},
            {"role": "user", "content": user},
        ],
        max_tokens=2048,
    )
    if result.degraded:
        return JSONResponse(
            {"detail": "No LLM reachable"}, status_code=503
        )
    text = result.content
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return JSONResponse(
            {"detail": "model returned no tag array"}, status_code=422
        )
    try:
        tags = _json.loads(text[start : end + 1])
        assert isinstance(tags, list)
    except Exception:
        return JSONResponse(
            {"detail": "model returned invalid JSON"}, status_code=422
        )
    return JSONResponse({"tags": tags})


_CONTEXTUALIZE_SYSTEM = """You organize industrial tags into an ISA-95 asset
model for a Unified Namespace.

Given the plant's tags and any existing assets, return ONLY JSON:
{{"assets": [{{"id": "<kebab-id>", "parent_id": "<id or null>",
  "asset_type": "plant|area|line|station|equipment|sensor", "name": "..."}}],
 "bindings": [{{"asset_id": "...", "device_id": "...", "tag_name": "...",
  "tag_class": "<one of: {classes}>"}}]}}

Rules: one plant root; group equipment under areas/lines sensibly; bind
EVERY tag to its most specific asset; reuse existing asset ids when they
fit; pick the most accurate tag_class (counters are good_count/reject_count,
kW loads are power_kw, kWh totals are energy_kwh, run/stop booleans are
run_state, quality checks like fill volume are quality_measurement)."""


@router.post(
    "/contextualize",
    dependencies=[Depends(require_permission(Permission.modify_config))],
)
async def contextualize(request: Request) -> JSONResponse:
    """Raw tag dump → proposed ISA-95 hierarchy + tag bindings. Body
    {apply: false} (default) returns the proposal; {apply: true} saves."""
    from runpilot.models.asset import Asset, TagBinding, TagClass

    llm = getattr(request.app.state, "llm", None)
    if llm is None:
        return JSONResponse({"detail": "AI agent disabled"}, status_code=503)
    body = await request.json()
    apply = bool(body.get("apply", False))

    asset_db = request.app.state.asset_db
    existing = asset_db.list_all()
    existing_ids = {a.id for a in existing}
    system = _CONTEXTUALIZE_SYSTEM.format(
        classes=", ".join(c.value for c in TagClass)
    )
    user = "PLANT TAGS:\n" + _generation_context(request)["tags"]
    if existing:
        user += "\n\nEXISTING ASSETS (reuse ids where sensible):\n" + "\n".join(
            f"- {a.id} ({a.asset_type.value}) parent={a.parent_id}"
            for a in existing
        )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    known_tags = {
        (d.id, t.name)
        for d in request.app.state.config.devices
        for g in d.poll_groups
        for t in g.tags
    }

    last_error = "unknown"
    for _ in range(2):
        result = await llm.chat(messages, max_tokens=3000)
        if result.degraded:
            return JSONResponse({"detail": "No LLM reachable"}, status_code=503)
        try:
            data = _extract_json(result.content)
            assets = [Asset.model_validate(a) for a in data.get("assets", [])]
            proposal_ids = existing_ids | {a.id for a in assets}
            for a in assets:
                if a.parent_id and a.parent_id not in proposal_ids:
                    raise ValueError(f"asset {a.id} has unknown parent")
            bindings = [
                TagBinding.model_validate(b) for b in data.get("bindings", [])
            ]
            for b in bindings:
                if (b.device_id, b.tag_name) not in known_tags:
                    raise ValueError(
                        f"binding references unknown tag "
                        f"{b.device_id}.{b.tag_name}"
                    )
                if b.asset_id not in proposal_ids:
                    raise ValueError(f"binding references unknown asset "
                                     f"{b.asset_id}")
            if apply:
                for a in assets:
                    asset_db.create_asset(a)
                for b in bindings:
                    asset_db.save_binding(b)
                for name in ("kpi", "uns"):
                    svc = getattr(request.app.state, name, None)
                    if svc is not None:
                        svc.reload_bindings()
                request.app.state.audit.log_event(
                    user_id=request.state.user.id,
                    action="ai_contextualize_applied",
                    target="assets",
                    details={"assets": len(assets), "bindings": len(bindings)},
                )
            return JSONResponse({
                "applied": apply,
                "assets": [a.model_dump(mode="json") for a in assets],
                "bindings": [b.model_dump(mode="json") for b in bindings],
            })
        except Exception as e:
            last_error = str(e)
            messages.append({"role": "assistant", "content": result.content})
            messages.append({
                "role": "user",
                "content": f"That proposal is invalid: {last_error}. "
                           "Return corrected JSON only.",
            })
    return JSONResponse(
        {"detail": f"Could not contextualize: {last_error}"}, status_code=422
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
    """Ingest a manual/SOP from pasted text (`content`) or an uploaded file of
    any common type (`file_b64` + `filename`: pdf, xlsx, docx, csv, txt, md…).
    Binary formats are extracted to text and stored as a .md alongside the
    plain-text ones so they re-ingest on restart."""
    import base64

    from runpilot.ai.rag.extract import extract_text

    body = await request.json()
    filename = str(body.get("filename", ""))
    content = body.get("content")
    file_b64 = body.get("file_b64")
    if not filename:
        return JSONResponse({"detail": "filename required"}, status_code=400)

    if isinstance(file_b64, str) and file_b64:
        try:
            data = base64.b64decode(file_b64.split(",")[-1])
            content = extract_text(filename, data)
        except ValueError as e:
            return JSONResponse({"detail": str(e)}, status_code=400)
        except Exception:
            return JSONResponse(
                {"detail": "Could not read that file"}, status_code=400
            )
        # store extracted text as .md so it re-ingests from the corpus
        filename = f"{Path(filename).stem}.md"
    elif not isinstance(content, str):
        return JSONResponse(
            {"detail": "content or file_b64 required"}, status_code=400
        )
    elif Path(filename).suffix not in (".md", ".txt"):
        filename = f"{Path(filename).stem}.md"  # normalize pasted text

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


@router.delete(
    "/knowledge/{filename}",
    dependencies=[Depends(require_permission(Permission.manage_knowledge))],
)
async def delete_knowledge(request: Request, filename: str) -> JSONResponse:
    """Remove a manual: delete the file and drop its chunks from the index."""
    root = Path(request.app.state.config.ai.knowledge_dir).resolve()
    target = (root / filename).resolve()
    if not target.is_relative_to(root) or "skills" in target.parts:
        return JSONResponse({"detail": "Invalid filename"}, status_code=400)
    if target.exists():
        target.unlink()
    retriever = getattr(request.app.state, "retriever", None)
    if retriever is not None:
        # drop chunks whose source is this file, then it's gone from search
        retriever._store = [
            d for d in retriever._store
            if d["metadata"].get("source") != filename
        ]
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="knowledge_delete", target=filename,
    )
    return JSONResponse({"detail": "deleted"})

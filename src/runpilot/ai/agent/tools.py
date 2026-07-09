"""Agent tool registry — RunPilot-specific tools with per-tool RBAC.

Mutating tools never execute inside the agent loop: they register a pending
action and the operator confirms via POST /api/ai/actions/{id}/confirm,
which re-checks RBAC and runs the existing guarded paths (alarm state
machine, WriteGuard).
"""

from __future__ import annotations

import json
import statistics
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from runpilot.security.rbac import Permission, check_permission

_JSON = dict[str, Any]


@dataclass
class Tool:
    name: str
    description: str
    parameters: _JSON  # JSON-schema properties
    handler: Callable[..., Awaitable[str]]
    permission: Permission
    mutating: bool = False
    required: list[str] = field(default_factory=list)

    def schema(self) -> _JSON:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": self.parameters,
                    "required": self.required,
                },
            },
        }


@dataclass
class ToolContext:
    user: Any
    asset_db: Any
    ts_db: Any
    audit: Any
    config: Any
    retriever: Any = None
    skills: Any = None
    runner: Any = None
    driver_manager: Any = None
    pending: Any = None  # PendingActions
    write_guard: Any = None  # shared so the rate-limit window persists
    live: Any = None  # LiveFeed — current values straight off the bus


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def schemas_for(self, user: Any) -> list[_JSON]:
        """RBAC-filtered — a viewer's agent never even sees mutating tools."""
        return [
            t.schema()
            for t in self._tools.values()
            if check_permission(user, t.permission)
        ]

    async def dispatch(self, name: str, args: _JSON, ctx: ToolContext) -> str:
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: unknown tool {name!r}"
        # defense in depth: re-check even though schemas_for already filtered
        if not check_permission(ctx.user, tool.permission):
            return f"Error: permission denied for {name!r}"
        if tool.mutating:
            if ctx.pending is None:
                return "Error: confirmations unavailable in this deployment"
            action_id = ctx.pending.add(name, args, ctx.user.id)
            return (
                f"PROPOSED (action_id={action_id}): {name} with {json.dumps(args)}. "
                "This requires the operator to confirm in the UI before it runs. "
                "Tell the operator what you propose and why."
            )
        try:
            return await tool.handler(ctx, **args)
        except TypeError as e:
            return f"Error: bad arguments for {name!r}: {e}"
        except Exception as e:
            return f"Error running {name!r}: {e}"


# ── Read-only tool handlers ─────────────────────────────────────────


def _iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


async def _query_timeseries(
    ctx: ToolContext,
    tag_id: str,
    start_iso: str,
    end_iso: str,
    device_id: str | None = None,
) -> str:
    rows = ctx.ts_db.query_range(tag_id, _iso(start_iso), _iso(end_iso), device_id)
    if not rows:
        return f"No data for {tag_id} in that range."
    values = [r["value"] for r in rows if r["value"] is not None]
    step = max(1, len(rows) // 50)
    sample = [
        {"t": str(r["timestamp"]), "v": r["value"]} for r in rows[::step]
    ][:50]
    stats = {
        "count": len(values),
        "min": min(values),
        "max": max(values),
        "mean": round(statistics.fmean(values), 4),
        "std": round(statistics.pstdev(values), 4) if len(values) > 1 else 0.0,
    }
    return json.dumps({"tag_id": tag_id, "stats": stats, "sample": sample})


async def _get_asset_tree(ctx: ToolContext, root_id: str | None = None) -> str:
    assets = (
        ctx.asset_db.get_children(root_id) if root_id else ctx.asset_db.list_all()
    )
    return json.dumps([
        {
            "id": a.id,
            "parent_id": a.parent_id,
            "type": a.asset_type.value,
            "name": a.name,
            "criticality": a.criticality.value,
            "status": a.status.value,
        }
        for a in assets
    ])


async def _list_alarms(
    ctx: ToolContext,
    state: str | None = None,
    severity: str | None = None,
    limit: int = 20,
) -> str:
    query = "SELECT * FROM alarms WHERE 1=1"
    params: list[Any] = []
    if state:
        query += " AND state = ?"
        params.append(state)
    if severity:
        query += " AND severity = ?"
        params.append(severity)
    query += " ORDER BY created_at DESC LIMIT ?"
    params.append(min(int(limit), 100))
    rows = ctx.asset_db.conn.execute(query, params).fetchall()
    return json.dumps([dict(r) for r in rows])


async def _get_production_summary(
    ctx: ToolContext, since_iso: str, equipment_id: str | None = None
) -> str:
    conn = ctx.asset_db.conn
    run_q = (
        "SELECT COUNT(*) AS runs, SUM(good_count) AS good, "
        "SUM(reject_count) AS reject, SUM(planned_downtime_s) AS planned_dt, "
        "SUM(unplanned_downtime_s) AS unplanned_dt "
        "FROM production_runs WHERE start_time >= ?"
    )
    params: list[Any] = [since_iso]
    if equipment_id:
        run_q += " AND line_id = ?"
        params.append(equipment_id)
    runs = dict(conn.execute(run_q, params).fetchone())

    dt_q = (
        "SELECT category, COUNT(*) AS events, "
        "SUM(strftime('%s', COALESCE(end_time, datetime('now'))) - "
        "strftime('%s', start_time)) AS seconds "
        "FROM downtime_events WHERE start_time >= ?"
    )
    params = [since_iso]
    if equipment_id:
        dt_q += " AND equipment_id = ?"
        params.append(equipment_id)
    dt_q += " GROUP BY category"
    downtime = [dict(r) for r in conn.execute(dt_q, params).fetchall()]
    return json.dumps({"production": runs, "downtime_by_category": downtime})


async def _explain_anomaly(
    ctx: ToolContext, tag_id: str, window_hours: float = 24
) -> str:
    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=float(window_hours))
    rows = ctx.ts_db.query_range(tag_id, start, end)
    values = [r["value"] for r in rows if r["value"] is not None]
    if len(values) < 4:
        return f"Not enough data for {tag_id} in the last {window_hours}h."
    last = values[-1]
    mean = statistics.fmean(values)
    std = statistics.pstdev(values)
    ordered = sorted(values)
    q1, q3 = ordered[len(ordered) // 4], ordered[3 * len(ordered) // 4]
    iqr = q3 - q1
    z = abs(last - mean) / std if std > 0 else 0.0
    iqr_out = iqr > 0 and (last < q1 - 1.5 * iqr or last > q3 + 1.5 * iqr)
    return json.dumps({
        "tag_id": tag_id,
        "window_hours": window_hours,
        "last_value": last,
        "mean": round(mean, 4),
        "std": round(std, 4),
        "q1": q1,
        "q3": q3,
        "zscore_of_last": round(z, 2),
        "zscore_anomalous": z > 3.0,
        "iqr_anomalous": iqr_out,
    })


async def _search_knowledge(
    ctx: ToolContext, query: str, asset_id: str | None = None, top_k: int = 5
) -> str:
    if ctx.retriever is None or ctx.retriever.doc_count == 0:
        return "Knowledge base is empty."
    results = await ctx.retriever.query(query, asset_filter=asset_id, top_k=top_k)
    return json.dumps(results)


async def _search_plant_log(
    ctx: ToolContext, query: str | None = None, asset_id: str | None = None,
    status: str | None = None,
) -> str:
    entries = ctx.asset_db.list_log_entries(
        asset_id=asset_id, status=status, query=query, limit=15,
    )
    out = []
    for e in entries:
        full = ctx.asset_db.get_log_entry(e["id"]) or e
        out.append({
            "id": e["id"], "title": e["title"], "body": e["body"],
            "asset_id": e["asset_id"], "category": e["category"],
            "status": e["status"],
            "logged_by": e["author"],  # attribute the entry to its technician
            "created_at": e["created_at"],
            # keep author on each comment so the agent can say who said what
            "comments": [
                {"by": c["author"], "text": c["body"], "at": c["created_at"]}
                for c in full.get("comments", [])
            ],
        })
    return json.dumps(out) if out else "No matching plant-log entries."


async def _get_live_values(
    ctx: ToolContext, asset_id: str | None = None, tag: str | None = None
) -> str:
    """Current values straight off the pipeline (LiveFeed last-value cache)."""
    from datetime import datetime, timezone

    live = getattr(ctx, "live", None)
    if live is None or not getattr(live, "last", None):
        return "No live values available (pipeline not running)."
    bound: set | None = None
    if asset_id:
        try:
            bound = {
                (b.device_id, b.tag_name)
                for b in ctx.asset_db.list_bindings(asset_id)
            }
        except Exception:
            bound = None
    now = datetime.now(timezone.utc)
    out = []
    for (dev, tid), r in live.last.items():
        if bound is not None and (dev, tid) not in bound:
            continue
        if tag and tag.lower() not in tid.lower():
            continue
        out.append({
            "tag": tid, "device": dev,
            "value": round(r.value, 3) if isinstance(r.value, (int, float))
            else r.value,
            "unit": r.unit, "quality": r.quality.value,
            "age_s": round((now - r.timestamp_utc).total_seconds(), 1),
        })
    out.sort(key=lambda x: x["tag"])
    return json.dumps(out[:80]) if out else "No matching live tags right now."


async def _get_workflow_status(
    ctx: ToolContext, workflow_id: str | None = None
) -> str:
    out = []
    for cfg, _ui in ctx.asset_db.list_workflows():
        if workflow_id and cfg.id != workflow_id:
            continue
        out.append({
            "id": cfg.id,
            "name": cfg.name,
            "enabled": cfg.enabled,
            "sources": cfg.sources,
            "transforms": [t.type for t in cfg.transforms],
            "destinations": cfg.destinations,
            "status": ctx.runner.status(cfg.id) if ctx.runner else {},
        })
    return json.dumps(out)


async def _get_kpis(
    ctx: ToolContext, asset_id: str | None = None, kpi: str | None = None
) -> str:
    values = ctx.ts_db.kpi_latest(asset_id=asset_id, kpi=kpi)
    if not values:
        return ("No KPI values yet — the KPI service computes OEE/energy/"
                "health once tags are bound to assets (Assets view).")
    for v in values:
        if hasattr(v["ts"], "isoformat"):
            v["ts"] = v["ts"].isoformat()
    return json.dumps(values)


async def _read_skill(ctx: ToolContext, name: str) -> str:
    skill = ctx.skills.get(name) if ctx.skills else None
    if not skill:
        return f"No skill named {name!r}."
    return skill.body


async def _never_runs(ctx: ToolContext, **kwargs: Any) -> str:
    raise RuntimeError("mutating tools execute via the confirm endpoint")


def build_registry() -> ToolRegistry:
    reg = ToolRegistry()
    num = {"type": "number"}
    string = {"type": "string"}
    reg.register(Tool(
        name="query_timeseries",
        description="Query sensor history: stats (min/max/mean/std) plus up to "
                    "50 sampled points for a tag between two ISO datetimes.",
        parameters={"tag_id": string, "start_iso": string, "end_iso": string,
                    "device_id": string},
        required=["tag_id", "start_iso", "end_iso"],
        handler=_query_timeseries,
        permission=Permission.view_data,
    ))
    reg.register(Tool(
        name="get_asset_tree",
        description="List the ISA-95 asset hierarchy (plant/area/line/equipment)."
                    " Pass root_id to get children of one asset.",
        parameters={"root_id": string},
        handler=_get_asset_tree,
        permission=Permission.view_data,
    ))
    reg.register(Tool(
        name="list_alarms",
        description="List alarms, optionally filtered by state "
                    "(active/acknowledged/cleared) and severity.",
        parameters={"state": string, "severity": string, "limit": num},
        handler=_list_alarms,
        permission=Permission.view_data,
    ))
    reg.register(Tool(
        name="get_production_summary",
        description="Production and downtime summary since an ISO datetime — "
                    "run/good/reject counts and downtime by category. Feeds "
                    "OEE analysis.",
        parameters={"since_iso": string, "equipment_id": string},
        required=["since_iso"],
        handler=_get_production_summary,
        permission=Permission.view_data,
    ))
    reg.register(Tool(
        name="explain_anomaly",
        description="Statistical check of a tag's latest value against its "
                    "recent window: z-score and IQR verdicts.",
        parameters={"tag_id": string, "window_hours": num},
        required=["tag_id"],
        handler=_explain_anomaly,
        permission=Permission.view_data,
    ))
    reg.register(Tool(
        name="search_knowledge",
        description="Semantic search over uploaded equipment manuals and SOPs.",
        parameters={"query": string, "asset_id": string, "top_k": num},
        required=["query"],
        handler=_search_knowledge,
        permission=Permission.view_data,
    ))
    reg.register(Tool(
        name="get_live_values",
        description="Current real-time values straight off the pipeline for "
                    "each tag (value, unit, quality, and how many seconds old "
                    "the reading is). Filter by asset_id or a tag substring. "
                    "Use this for 'right now' questions.",
        parameters={"asset_id": string, "tag": string},
        handler=_get_live_values,
        permission=Permission.view_data,
    ))
    reg.register(Tool(
        name="search_plant_log",
        description="Search the technician plant log: past issues, fixes, and "
                    "notes logged against equipment, with who logged each one "
                    "(logged_by) and their comment threads (each comment has "
                    "'by'). Use this to see what a technician did last time a "
                    "similar problem occurred, and to name who did it.",
        parameters={"query": string, "asset_id": string, "status": string},
        handler=_search_plant_log,
        permission=Permission.view_data,
    ))
    reg.register(Tool(
        name="get_workflow_status",
        description="List configured data workflows with enabled state and "
                    "runtime status (readings in/out, last error).",
        parameters={"workflow_id": string},
        handler=_get_workflow_status,
        permission=Permission.view_data,
    ))
    reg.register(Tool(
        name="get_kpis",
        description="Latest computed KPIs per asset: oee (+availability/"
                    "performance/quality), power_avg, energy_kwh_1h, cp/cpk, "
                    "health_score (0-100).",
        parameters={"asset_id": string, "kpi": string},
        handler=_get_kpis,
        permission=Permission.view_data,
    ))
    reg.register(Tool(
        name="read_skill",
        description="Read the full text of a named skill (procedure/playbook) "
                    "from the skill index in your instructions.",
        parameters={"name": string},
        required=["name"],
        handler=_read_skill,
        permission=Permission.view_data,
    ))
    reg.register(Tool(
        name="acknowledge_alarm",
        description="Propose acknowledging an alarm. Requires operator "
                    "confirmation in the UI before it runs.",
        parameters={"alarm_id": string},
        required=["alarm_id"],
        handler=_never_runs,
        permission=Permission.acknowledge_alarm,
        mutating=True,
    ))
    reg.register(Tool(
        name="propose_plc_write",
        description="Propose writing a value to a writable PLC tag. Requires "
                    "operator confirmation; WriteGuard (kill-switch, rate "
                    "limit) still applies at execution.",
        parameters={"device_id": string, "tag_id": string,
                    "value": {"type": ["number", "boolean"]}},
        required=["device_id", "tag_id", "value"],
        handler=_never_runs,
        permission=Permission.plc_write,
        mutating=True,
    ))
    return reg


# ── Confirmed-action execution (called by the confirm endpoint) ────


async def execute_action(
    name: str, args: _JSON, ctx: ToolContext
) -> tuple[int, str]:
    """Run a confirmed mutating action through the existing guarded paths."""
    if name == "acknowledge_alarm":
        from runpilot.api.routes.alarms import acknowledge_alarm

        return acknowledge_alarm(
            ctx.asset_db, ctx.audit, ctx.user, str(args["alarm_id"])
        )

    if name == "propose_plc_write":
        from runpilot.security.write_guard import WriteGuard

        device_id, tag_id = str(args["device_id"]), str(args["tag_id"])
        device = next(
            (d for d in ctx.config.devices if d.id == device_id), None
        )
        if device is None:
            return 404, f"Unknown device {device_id!r}"
        tag = next(
            (t for g in device.poll_groups for t in g.tags if t.name == tag_id),
            None,
        )
        if tag is None:
            return 404, f"Unknown tag {tag_id!r} on {device_id!r}"
        guard = ctx.write_guard or WriteGuard(ctx.config.security, ctx.audit)
        try:
            guard.authorize_write(ctx.user, tag, tag_id)
        except PermissionError as e:
            return 403, str(e)
        driver = (
            ctx.driver_manager.get_driver(device_id)
            if ctx.driver_manager
            else None
        )
        if driver is None:
            return 503, "PLC write path not wired (driver not running)"
        try:
            await driver.write_tag(tag_id, args["value"])
        except Exception as e:
            return 502, f"Write failed: {e}"
        return 200, f"Wrote {args['value']} to {device_id}.{tag_id}"

    return 400, f"Unknown action {name!r}"


def new_action_id() -> str:
    return uuid.uuid4().hex[:12]

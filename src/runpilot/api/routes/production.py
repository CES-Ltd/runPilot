"""Production routes — operator andon (downtime) + shift/daily reports."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from runpilot.models.production import DowntimeEvent
from runpilot.security.rbac import Permission, require_permission

router = APIRouter(tags=["production"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _current_shift(asset_db: Any, now: datetime) -> Any:
    """Row of the shift covering `now`, or None."""
    return asset_db.conn.execute(
        "SELECT * FROM shifts WHERE start_time <= ? AND end_time > ? "
        "ORDER BY start_time DESC LIMIT 1",
        (now.isoformat(), now.isoformat()),
    ).fetchone()


# ── Andon: one-tap downtime ─────────────────────────────────────────


@router.post(
    "/api/downtime",
    dependencies=[Depends(require_permission(Permission.acknowledge_alarm))],
)
async def start_downtime(request: Request) -> JSONResponse:
    body = await request.json()
    equipment_id = str(body.get("equipment_id", "")).strip()
    if not equipment_id:
        return JSONResponse(
            {"detail": "equipment_id required"}, status_code=400
        )
    asset_db = request.app.state.asset_db
    now = _now()
    shift = _current_shift(asset_db, now)
    try:
        event = DowntimeEvent(
            id="dt-" + uuid4().hex[:12],
            equipment_id=equipment_id,
            start_time=now,
            category=body.get("category"),
            subcategory=str(body.get("subcategory") or ""),
            reason=str(body.get("reason") or ""),
            shift_id=shift["id"] if shift else None,
        )
    except ValidationError as e:
        return JSONResponse({"detail": e.errors()}, status_code=400)

    asset_db.conn.execute(
        "INSERT INTO downtime_events "
        "(id, equipment_id, start_time, end_time, category, "
        "subcategory, reason, shift_id) "
        "VALUES (?, ?, ?, NULL, ?, ?, ?, ?)",
        (
            event.id,
            event.equipment_id,
            event.start_time.isoformat(),
            event.category.value,
            event.subcategory,
            event.reason,
            event.shift_id,
        ),
    )
    asset_db.conn.commit()
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="downtime_start",
        target=event.id,
        details={
            "equipment_id": event.equipment_id,
            "category": event.category.value,
            "reason": event.reason,
        },
    )
    row = asset_db.conn.execute(
        "SELECT * FROM downtime_events WHERE id = ?", (event.id,)
    ).fetchone()
    return JSONResponse(dict(row))


@router.post(
    "/api/downtime/{downtime_id}/end",
    dependencies=[Depends(require_permission(Permission.acknowledge_alarm))],
)
async def end_downtime(request: Request, downtime_id: str) -> JSONResponse:
    asset_db = request.app.state.asset_db
    row = asset_db.conn.execute(
        "SELECT * FROM downtime_events WHERE id = ?", (downtime_id,)
    ).fetchone()
    if not row:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    if row["end_time"]:
        return JSONResponse({"detail": "Already ended"}, status_code=400)
    asset_db.conn.execute(
        "UPDATE downtime_events SET end_time = ? WHERE id = ?",
        (_now().isoformat(), downtime_id),
    )
    asset_db.conn.commit()
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="downtime_end",
        target=downtime_id,
        details={"equipment_id": row["equipment_id"]},
    )
    updated = asset_db.conn.execute(
        "SELECT * FROM downtime_events WHERE id = ?", (downtime_id,)
    ).fetchone()
    return JSONResponse(dict(updated))


@router.get(
    "/api/downtime",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_downtime(
    request: Request,
    since: str | None = None,
    equipment_id: str | None = None,
) -> JSONResponse:
    query = "SELECT * FROM downtime_events WHERE 1=1"
    params: list[Any] = []
    if since:
        try:
            datetime.fromisoformat(since)
        except ValueError:
            return JSONResponse(
                {"detail": "since must be an ISO timestamp"}, status_code=400
            )
        query += " AND start_time >= ?"
        params.append(since)
    if equipment_id:
        query += " AND equipment_id = ?"
        params.append(equipment_id)
    query += " ORDER BY start_time DESC LIMIT 100"
    rows = request.app.state.asset_db.conn.execute(query, params).fetchall()
    return JSONResponse([dict(r) for r in rows])


# ── Reports: shift handover + daily ─────────────────────────────────


def _gather_window(
    request: Request, start: datetime, end: datetime
) -> dict[str, Any]:
    """Everything a handover needs, within [start, end)."""
    asset_db = request.app.state.asset_db
    s, e = start.isoformat(), end.isoformat()

    alarm_rows = asset_db.conn.execute(
        "SELECT * FROM alarms WHERE created_at >= ? AND created_at < ? "
        "ORDER BY created_at DESC",
        (s, e),
    ).fetchall()
    by_severity: dict[str, int] = {}
    for r in alarm_rows:
        by_severity[r["severity"]] = by_severity.get(r["severity"], 0) + 1

    runs = asset_db.conn.execute(
        "SELECT * FROM production_runs WHERE start_time < ? "
        "AND (end_time IS NULL OR end_time > ?)",
        (e, s),
    ).fetchall()
    production = {
        "runs": [dict(r) for r in runs],
        "good_count": sum(r["good_count"] or 0 for r in runs),
        "reject_count": sum(r["reject_count"] or 0 for r in runs),
        "planned_downtime_s": sum(r["planned_downtime_s"] or 0 for r in runs),
        "unplanned_downtime_s": sum(
            r["unplanned_downtime_s"] or 0 for r in runs
        ),
    }

    downtime = asset_db.conn.execute(
        "SELECT * FROM downtime_events WHERE start_time < ? "
        "AND (end_time IS NULL OR end_time > ?) ORDER BY start_time DESC",
        (e, s),
    ).fetchall()

    kpis: list[dict[str, Any]] = []
    try:  # kpi table may be empty or the query unavailable — report without
        for v in request.app.state.ts_db.kpi_latest():
            if v["kpi"].startswith(("oee", "energy", "power")):
                if isinstance(v["ts"], datetime):
                    v["ts"] = v["ts"].isoformat()
                kpis.append(v)
    except Exception:
        kpis = []

    return {
        "window": {"start": s, "end": e},
        "alarms": {
            "total": len(alarm_rows),
            "by_severity": by_severity,
            "top": [dict(r) for r in alarm_rows[:10]],
        },
        "production": production,
        "downtime": [dict(r) for r in downtime],
        "kpis": kpis,
    }


def _render_markdown(title: str, data: dict[str, Any]) -> str:
    """Rule-based fallback template when no LLM is configured."""
    a, p = data["alarms"], data["production"]
    sev = ", ".join(
        f"{k}: {v}" for k, v in sorted(a["by_severity"].items())
    ) or "none"
    lines = [
        f"# {title}",
        f"Window: {data['window']['start']} to {data['window']['end']}",
        "",
        "## Alarms",
        f"- Total: {a['total']} ({sev})",
        "",
        "## Production",
        f"- Good: {p['good_count']}, Rejects: {p['reject_count']}",
        f"- Downtime: {p['planned_downtime_s']:.0f}s planned, "
        f"{p['unplanned_downtime_s']:.0f}s unplanned",
        "",
        "## Downtime events",
    ]
    for d in data["downtime"]:
        lines.append(
            f"- {d['equipment_id']}: {d['category']} "
            f"({d['reason'] or 'no reason'}) from {d['start_time']} "
            f"to {d['end_time'] or 'ongoing'}"
        )
    if not data["downtime"]:
        lines.append("- none")
    if data["kpis"]:
        lines += ["", "## KPIs"]
        lines += [
            f"- {k['asset_id']} {k['kpi']}: {k['value']}"
            for k in data["kpis"]
        ]
    return "\n".join(lines)


_REPORT_PROMPT = """You are writing a {kind} report for a factory supervisor.
Write a concise markdown report (headings, bullets) from the data below.
Highlight anything abnormal and suggest follow-ups for the next shift.
Use ONLY this data — do not invent numbers.

DATA:
{data}"""


async def _report_response(
    request: Request, kind: str, title: str, data: dict[str, Any]
) -> JSONResponse:
    llm = getattr(request.app.state, "llm", None)
    if llm is None:
        markdown = _render_markdown(title, data)
    else:
        # generate() walks the fallback chain and lands on rule-based
        # advisory text when no endpoint is reachable — never raises.
        prompt = _REPORT_PROMPT.format(
            kind=kind, data=json.dumps(data, default=str)
        )
        markdown = await llm.generate(prompt)
    return JSONResponse({"markdown": markdown, "data": data})


@router.get(
    "/api/reports/shift-handover",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def shift_handover(request: Request) -> JSONResponse:
    now = _now()
    shift = _current_shift(request.app.state.asset_db, now)
    if shift:
        start = datetime.fromisoformat(shift["start_time"])
        end = datetime.fromisoformat(shift["end_time"])
        title = f"Shift handover — {shift['name']}"
    else:  # no shift covers now — fall back to the trailing 8 hours
        start, end = now - timedelta(hours=8), now
        title = "Shift handover — trailing 8h"
    data = _gather_window(request, start, end)
    data["shift"] = dict(shift) if shift else None
    return await _report_response(request, "shift handover", title, data)


@router.get(
    "/api/reports/daily",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def daily_report(
    request: Request, date: str | None = None
) -> JSONResponse:
    if date:
        try:
            day = datetime.strptime(date, "%Y-%m-%d").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            return JSONResponse(
                {"detail": "date must be YYYY-MM-DD"}, status_code=400
            )
    else:
        day = _now().replace(hour=0, minute=0, second=0, microsecond=0)
    start, end = day, day + timedelta(days=1)
    data = _gather_window(request, start, end)
    data["energy"] = [
        k for k in data["kpis"]
        if "energy" in k["kpi"] or "power" in k["kpi"]
    ]
    title = f"Daily report — {start.date().isoformat()}"
    return await _report_response(request, "daily production", title, data)

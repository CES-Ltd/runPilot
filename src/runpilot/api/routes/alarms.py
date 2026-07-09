"""Alarm routes — list, acknowledge, shelve."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from runpilot.models.alarm import Alarm, AlarmState
from runpilot.security.rbac import Permission, require_permission

router = APIRouter(prefix="/api/alarms", tags=["alarms"])

_MAX_SHELVE_MIN = 480


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@router.get(
    "",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_alarms(
    request: Request,
    state: str | None = None,
    severity: str | None = None,
    category: str | None = None,
    include_shelved: bool = False,
) -> JSONResponse:
    asset_db = request.app.state.asset_db
    query = "SELECT * FROM alarms WHERE 1=1"
    params: list[Any] = []
    if state:
        query += " AND state = ?"
        params.append(state)
    if severity:
        query += " AND severity = ?"
        params.append(severity)
    if category:
        query += " AND category = ?"
        params.append(category)
    if not include_shelved:
        query += " AND (shelved_until IS NULL OR shelved_until < ?)"
        params.append(_now_iso())
    query += " ORDER BY created_at DESC LIMIT 100"
    rows = asset_db.conn.execute(query, params).fetchall()
    now = _now_iso()
    out = []
    for r in rows:
        d = dict(r)
        d["shelved"] = bool(d.get("shelved_until") and d["shelved_until"] > now)
        d["escalated"] = bool(d.get("escalated_at"))
        out.append(d)
    return JSONResponse(out)


@router.post(
    "/{alarm_id}/shelve",
    dependencies=[Depends(require_permission(Permission.acknowledge_alarm))],
)
async def shelve(request: Request, alarm_id: str) -> JSONResponse:
    """Suppress an alarm from default views for N minutes (max 8h). The
    alarm keeps its state — shelving is an attribute, not a transition."""
    body = await request.json()
    minutes = int(body.get("minutes", 60))
    if not 1 <= minutes <= _MAX_SHELVE_MIN:
        return JSONResponse(
            {"detail": f"minutes must be 1-{_MAX_SHELVE_MIN}"}, status_code=400
        )
    asset_db = request.app.state.asset_db
    until = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
    cur = asset_db.conn.execute(
        "UPDATE alarms SET shelved_until = ? WHERE id = ? "
        "AND state != 'cleared'",
        (until, alarm_id),
    )
    asset_db.conn.commit()
    if not cur.rowcount:
        return JSONResponse(
            {"detail": "not found or already cleared"}, status_code=404
        )
    request.app.state.audit.log_event(
        user_id=request.state.user.id,
        action="alarm_shelve",
        target=alarm_id,
        details={"minutes": minutes, "until": until},
    )
    return JSONResponse({"detail": "shelved", "shelved_until": until})


def acknowledge_alarm(asset_db, audit, user, alarm_id: str) -> tuple[int, str]:
    """Shared by the route and the AI agent's confirm path.

    Returns (status_code, detail).
    """
    row = asset_db.conn.execute(
        "SELECT * FROM alarms WHERE id = ?", (alarm_id,)
    ).fetchone()
    if not row:
        return 404, "Not found"

    alarm = Alarm(**dict(row))
    try:
        alarm.transition(AlarmState.acknowledged)
    except ValueError as e:
        return 400, str(e)

    asset_db.conn.execute(
        "UPDATE alarms SET state = ?, acknowledged_at = ? WHERE id = ?",
        (alarm.state.value, alarm.acknowledged_at.isoformat(), alarm_id),
    )
    asset_db.conn.commit()
    audit.log_event(
        user_id=user.id,
        action="alarm_acknowledge",
        target=alarm_id,
        details={"severity": row["severity"], "tag_id": row["tag_id"]},
    )
    return 200, "Acknowledged"


@router.post(
    "/{alarm_id}/acknowledge",
    dependencies=[Depends(require_permission(Permission.acknowledge_alarm))],
)
async def acknowledge(request: Request, alarm_id: str) -> JSONResponse:
    status, detail = acknowledge_alarm(
        request.app.state.asset_db,
        request.app.state.audit,
        request.state.user,
        alarm_id,
    )
    return JSONResponse(
        {"detail": detail, "alarm_id": alarm_id}, status_code=status
    )

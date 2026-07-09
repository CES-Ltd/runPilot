"""Alarm routes — list, acknowledge."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from runpilot.models.alarm import Alarm, AlarmState
from runpilot.security.rbac import Permission, require_permission

router = APIRouter(prefix="/api/alarms", tags=["alarms"])


@router.get(
    "",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def list_alarms(
    request: Request,
    state: str | None = None,
    severity: str | None = None,
    category: str | None = None,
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
    query += " ORDER BY created_at DESC LIMIT 100"
    rows = asset_db.conn.execute(query, params).fetchall()
    return JSONResponse([dict(r) for r in rows])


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

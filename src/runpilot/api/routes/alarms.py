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
    query += " ORDER BY created_at DESC LIMIT 100"
    rows = asset_db.conn.execute(query, params).fetchall()
    return JSONResponse([dict(r) for r in rows])


@router.post(
    "/{alarm_id}/acknowledge",
    dependencies=[Depends(require_permission(Permission.acknowledge_alarm))],
)
async def acknowledge(request: Request, alarm_id: str) -> JSONResponse:
    user = request.state.user
    asset_db = request.app.state.asset_db
    row = asset_db.conn.execute(
        "SELECT * FROM alarms WHERE id = ?", (alarm_id,)
    ).fetchone()
    if not row:
        return JSONResponse({"detail": "Not found"}, status_code=404)

    alarm = Alarm(**dict(row))
    try:
        alarm.transition(AlarmState.acknowledged)
    except ValueError as e:
        return JSONResponse({"detail": str(e)}, status_code=400)

    asset_db.conn.execute(
        "UPDATE alarms SET state = ?, acknowledged_at = ? WHERE id = ?",
        (alarm.state.value, alarm.acknowledged_at.isoformat(), alarm_id),
    )
    asset_db.conn.commit()

    audit = request.app.state.audit
    audit.log_event(
        user_id=user.id,
        action="alarm_acknowledge",
        target=alarm_id,
        details={"severity": row["severity"], "tag_id": row["tag_id"]},
    )

    return JSONResponse({"detail": "Acknowledged", "alarm_id": alarm_id})

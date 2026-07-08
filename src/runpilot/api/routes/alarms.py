"""Alarm routes — list, acknowledge."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from runpilot.models.alarm import AlarmState
from runpilot.security.rbac import Permission, check_permission

router = APIRouter(prefix="/api/alarms", tags=["alarms"])


@router.get("")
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


@router.post("/{alarm_id}/acknowledge")
async def acknowledge(request: Request, alarm_id: str) -> JSONResponse:
    user = getattr(request.state, "user", None)
    if not user or not check_permission(user, Permission.acknowledge_alarm):
        return JSONResponse({"detail": "Forbidden"}, status_code=403)
    asset_db = request.app.state.asset_db
    row = asset_db.conn.execute(
        "SELECT state FROM alarms WHERE id = ?", (alarm_id,)
    ).fetchone()
    if not row:
        return JSONResponse({"detail": "Not found"}, status_code=404)
    if row["state"] != AlarmState.active.value:
        return JSONResponse(
            {"detail": f"Cannot acknowledge alarm in state '{row['state']}'"},
            status_code=400,
        )
    from datetime import datetime, timezone
    asset_db.conn.execute(
        "UPDATE alarms SET state = ?, acknowledged_at = ? WHERE id = ?",
        (
            AlarmState.acknowledged.value,
            datetime.now(timezone.utc).isoformat(),
            alarm_id,
        ),
    )
    asset_db.conn.commit()
    return JSONResponse({"detail": "Acknowledged", "alarm_id": alarm_id})

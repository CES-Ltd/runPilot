"""Sensor data routes — live SSE + historical queries."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from runpilot.security.rbac import Permission, require_permission

router = APIRouter(prefix="/api/sensors", tags=["sensors"])


@router.get(
    "/live",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def live_stream(request: Request) -> StreamingResponse:
    async def event_generator():
        while True:
            if await request.is_disconnected():
                break
            yield f"data: {json.dumps({'type': 'heartbeat'})}\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.get(
    "/{tag_id}/history",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def history(
    request: Request,
    tag_id: str,
    start: str = Query(..., description="ISO datetime"),
    end: str = Query(..., description="ISO datetime"),
) -> JSONResponse:
    ts_db = request.app.state.ts_db
    try:
        start_dt = datetime.fromisoformat(start)
        end_dt = datetime.fromisoformat(end)
    except ValueError:
        return JSONResponse(
            {"detail": "Invalid datetime format"}, status_code=400
        )
    if start_dt >= end_dt:
        return JSONResponse(
            {"detail": "start must be before end"}, status_code=400
        )
    rows = ts_db.query_range(tag_id, start_dt, end_dt)
    for r in rows:
        for k, v in r.items():
            if isinstance(v, (datetime, date)):
                r[k] = v.isoformat()
    return JSONResponse(rows)

"""Sensor data routes — live SSE + historical queries."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from runpilot.security.rbac import Permission, require_permission

router = APIRouter(prefix="/api/sensors", tags=["sensors"])


_HEARTBEAT = f"data: {json.dumps({'type': 'heartbeat'})}\n\n"
_HEARTBEAT_S = 15.0


@router.get(
    "/live",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def live_stream(
    request: Request,
    tags: str | None = Query(default=None, description="Comma-separated tag ids"),
) -> StreamingResponse:
    live = getattr(request.app.state, "live", None)
    tag_filter = (
        {t.strip() for t in tags.split(",") if t.strip()} if tags else None
    )

    async def event_generator():
        if live is None:
            # dev mode / tests: no bus wired — heartbeats only
            while not await request.is_disconnected():
                yield _HEARTBEAT
                await asyncio.sleep(1)
            return

        queue = live.register()
        try:
            while not await request.is_disconnected():
                try:
                    r = await asyncio.wait_for(queue.get(), timeout=_HEARTBEAT_S)
                except asyncio.TimeoutError:
                    yield _HEARTBEAT
                    continue
                if tag_filter and r.tag_id not in tag_filter:
                    continue
                yield "data: " + json.dumps({
                    "type": "reading",
                    "tag_id": r.tag_id,
                    "device_id": r.device_id,
                    "value": r.value,
                    "timestamp": r.timestamp_utc.isoformat(),
                    "quality": r.quality.value,
                    "unit": r.unit,
                }) + "\n\n"
        finally:
            live.unregister(queue)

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

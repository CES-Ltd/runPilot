"""Sensor data routes — live SSE + historical queries."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

router = APIRouter(prefix="/api/sensors", tags=["sensors"])


@router.get("/live")
async def live_stream(request: Request) -> StreamingResponse:
    async def event_generator():
        while True:
            if await request.is_disconnected():
                break
            yield f"data: {json.dumps({'type': 'heartbeat'})}\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.get("/{tag_id}/history")
async def history(
    request: Request,
    tag_id: str,
    start: str = Query(..., description="ISO datetime"),
    end: str = Query(..., description="ISO datetime"),
) -> JSONResponse:
    ts_db = request.app.state.ts_db
    start_dt = datetime.fromisoformat(start)
    end_dt = datetime.fromisoformat(end)
    rows = ts_db.query_range(tag_id, start_dt, end_dt)
    for r in rows:
        for k, v in r.items():
            if isinstance(v, (datetime, date)):
                r[k] = v.isoformat()
    return JSONResponse(rows)

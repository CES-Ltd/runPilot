"""KPI routes — latest values, ranges, and the KPI catalogue."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from runpilot.security.rbac import Permission, require_permission

router = APIRouter(prefix="/api/kpi", tags=["kpi"])

KPI_DEFS = {
    "oee": "Overall equipment effectiveness (A x P x Q)",
    "oee_availability": "Run time / wall time",
    "oee_performance": "Actual rate vs ideal_rate_per_min (asset metadata)",
    "oee_quality": "Good units / total units",
    "power_avg": "Mean bound power (kW) per window",
    "energy_kwh_1h": "Energy consumption rate (kWh/h)",
    "cp": "Process capability (spread)",
    "cpk": "Process capability (centering) from quality bindings",
    "health_score": "Asset health 0-100 (anomaly rate + vibration trend)",
}


@router.get(
    "/defs",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def kpi_defs() -> JSONResponse:
    return JSONResponse({"kpis": KPI_DEFS})


@router.get(
    "/latest",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def kpi_latest(
    request: Request,
    asset_id: str | None = None,
    kpi: str | None = None,
) -> JSONResponse:
    values = request.app.state.ts_db.kpi_latest(asset_id=asset_id, kpi=kpi)
    for v in values:
        if isinstance(v["ts"], datetime):
            v["ts"] = v["ts"].isoformat()
    return JSONResponse({"values": values})


@router.get(
    "/range",
    dependencies=[Depends(require_permission(Permission.view_data))],
)
async def kpi_range(
    request: Request,
    kpi: str = Query(...),
    asset_id: str = Query(...),
    start: str = Query(...),
    end: str = Query(...),
) -> JSONResponse:
    try:
        start_dt = datetime.fromisoformat(start)
        end_dt = datetime.fromisoformat(end)
    except ValueError:
        return JSONResponse({"detail": "Invalid datetime"}, status_code=400)
    rows = request.app.state.ts_db.kpi_range(kpi, asset_id, start_dt, end_dt)
    for r in rows:
        if isinstance(r["ts"], datetime):
            r["ts"] = r["ts"].isoformat()
    return JSONResponse({"values": rows})

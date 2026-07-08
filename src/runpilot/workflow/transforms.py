"""Built-in workflow transforms."""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any


async def unit_convert(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    factor = params.get("factor", 1.0)
    offset = params.get("offset", 0.0)
    for r in readings:
        r["value"] = r["value"] * factor + offset
    return readings


async def deadband_filter(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    deadband = params["deadband"]
    state: dict[str, float] = params.setdefault("_state", {})
    out = []
    for r in readings:
        tid = r["tag_id"]
        if tid not in state or abs(r["value"] - state[tid]) >= deadband:
            state[tid] = r["value"]
            out.append(r)
    return out


async def rolling_average(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    window = params.get("window_size", 5)
    state: dict[str, deque] = params.setdefault("_state", defaultdict(deque))
    for r in readings:
        buf = state[r["tag_id"]]
        buf.append(r["value"])
        if len(buf) > window:
            buf.popleft()
        r["value"] = sum(buf) / len(buf)
    return readings


async def aggregate(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    if not readings:
        return []
    values = [r["value"] for r in readings]
    return [
        {
            "tag_id": readings[0]["tag_id"],
            "min": min(values),
            "max": max(values),
            "mean": sum(values) / len(values),
            "count": len(values),
            "timestamp": readings[-1].get("timestamp"),
        }
    ]


async def threshold_check(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    lo = params.get("lo", float("-inf"))
    hi = params.get("hi", float("inf"))
    severity = params.get("severity", "medium")
    for r in readings:
        if r["value"] < lo or r["value"] > hi:
            r["alarm"] = {
                "severity": severity,
                "message": f"Value {r['value']} outside [{lo}, {hi}]",
            }
    return readings


async def rate_of_change(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    max_rate = params["max_rate"]
    state: dict[str, dict] = params.setdefault("_state", {})
    for r in readings:
        tid = r["tag_id"]
        ts = r.get("timestamp", 0)
        if isinstance(ts, str):
            ts = 0
        if tid in state:
            dt = ts - state[tid]["ts"] if ts and state[tid]["ts"] else 1.0
            if dt > 0:
                roc = abs(r["value"] - state[tid]["val"]) / dt
                r["rate_of_change"] = roc
                if roc > max_rate:
                    r["alarm"] = {
                        "severity": "high",
                        "message": f"Rate {roc:.2f} exceeds {max_rate}",
                    }
        state[tid] = {"val": r["value"], "ts": ts}
    return readings


async def interpolate(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    _ = params.get("max_gap_s", 60)
    return readings


async def rename(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    mapping: dict[str, str] = params.get("mapping", {})
    for r in readings:
        if r["tag_id"] in mapping:
            r["tag_id"] = mapping[r["tag_id"]]
    return readings


TRANSFORM_REGISTRY: dict[str, Any] = {
    "unit_convert": unit_convert,
    "deadband_filter": deadband_filter,
    "rolling_average": rolling_average,
    "aggregate": aggregate,
    "threshold_check": threshold_check,
    "rate_of_change": rate_of_change,
    "interpolate": interpolate,
    "rename": rename,
}

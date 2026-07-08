"""Built-in workflow transforms."""

from __future__ import annotations

from collections import deque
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
    # engine pre-seeds _state with a plain dict — don't index like a defaultdict
    state: dict[str, deque] = params.setdefault("_state", {})
    for r in readings:
        buf = state.setdefault(r["tag_id"], deque())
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
                "threshold": hi if r["value"] > hi else lo,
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
                        "threshold": max_rate,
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

_SEVERITIES = ["critical", "high", "medium", "low", "info"]

# Param descriptors for the workflow-builder UI. One source of truth:
# a new transform added here shows up in the palette automatically.
TRANSFORM_SCHEMAS: dict[str, dict[str, Any]] = {
    "unit_convert": {
        "label": "Unit Convert",
        "description": "value = value * factor + offset",
        "params": [
            {"name": "factor", "type": "number", "default": 1.0},
            {"name": "offset", "type": "number", "default": 0.0},
        ],
    },
    "deadband_filter": {
        "label": "Deadband Filter",
        "description": "Drop readings that changed less than the deadband",
        "params": [
            {"name": "deadband", "type": "number", "required": True},
        ],
    },
    "rolling_average": {
        "label": "Rolling Average",
        "description": "Smooth values over a sliding window per tag",
        "params": [
            {"name": "window_size", "type": "number", "default": 5},
        ],
    },
    "aggregate": {
        "label": "Aggregate",
        "description": "Collapse the batch to min/max/mean/count",
        "params": [],
    },
    "threshold_check": {
        "label": "Threshold Check",
        "description": "Attach an alarm when value leaves [lo, hi]",
        "params": [
            {"name": "lo", "type": "number"},
            {"name": "hi", "type": "number"},
            {"name": "severity", "type": "select", "options": _SEVERITIES,
             "default": "medium"},
        ],
    },
    "rate_of_change": {
        "label": "Rate of Change",
        "description": "Attach a high alarm when |dv/dt| exceeds max_rate",
        "params": [
            {"name": "max_rate", "type": "number", "required": True},
        ],
    },
    "interpolate": {
        "label": "Interpolate",
        "description": "Fill gaps (currently pass-through)",
        "params": [
            {"name": "max_gap_s", "type": "number", "default": 60},
        ],
    },
    "rename": {
        "label": "Rename Tags",
        "description": "Map tag ids to new names",
        "params": [
            {"name": "mapping", "type": "dict", "default": {}},
        ],
    },
}

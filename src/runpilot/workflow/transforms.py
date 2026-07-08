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


async def expression(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    """Code-based transform — safe Python expressions via simpleeval.

    `where` filters readings, `expression` rewrites value. Names available:
    value, tag_id, device_id, timestamp, quality, unit.
    """
    from simpleeval import simple_eval  # same safe-eval as the enricher

    expr = params.get("expression")
    where = params.get("where")
    out = []
    for r in readings:
        names = {
            "value": r.get("value"),
            "tag_id": r.get("tag_id"),
            "device_id": r.get("device_id"),
            "timestamp": r.get("timestamp"),
            "quality": r.get("quality"),
            "unit": r.get("unit"),
        }
        if where and not simple_eval(where, names=names):
            continue
        if expr:
            r["value"] = simple_eval(expr, names=names)
        out.append(r)
    return out


async def anomaly_detect(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    """Statistical anomaly node — z-score + IQR over a rolling window."""
    from runpilot.ai.anomaly.detector import AnomalyDetector
    from runpilot.config.schema import AnomalyConfig

    state = params.setdefault("_state", {})
    detector = state.get("_detector")
    if detector is None:
        detector = AnomalyDetector(AnomalyConfig(
            zscore_threshold=params.get("zscore_threshold", 3.0),
            iqr_multiplier=params.get("iqr_multiplier", 1.5),
        ))
        state["_detector"] = detector
    severity = params.get("severity", "medium")
    for r in readings:
        value = r.get("value")
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        ts = r.get("timestamp") or 0
        results = detector.detect(r["tag_id"], float(value), float(ts))
        hits = [res for res in results if res.is_anomaly]
        if hits:
            worst = max(hits, key=lambda res: res.score)
            r["anomaly_score"] = round(worst.score, 3)
            r["alarm"] = {
                "severity": severity,
                "message": (
                    f"Anomaly on {r['tag_id']}: value {value} "
                    f"({worst.detector} score {worst.score:.2f})"
                ),
                "threshold": params.get("zscore_threshold", 3.0),
            }
    return readings


async def ai_analyze(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    """LLM analysis node — cooldown-gated, summarizes buffered stats and
    attaches the insight to the batch (optionally as an info alarm).

    # ponytail: awaits the LLM inline (one stall per cooldown window);
    # move to a fire-and-forget task if workflows ever need tighter loops.
    """
    services = params.get("_services") or {}
    llm = services.get("llm")
    state = params.setdefault("_state", {})
    stats = state.setdefault("stats", {})
    for r in readings:
        v = r.get("value")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            s = stats.setdefault(
                r["tag_id"], {"count": 0, "min": v, "max": v, "sum": 0.0}
            )
            s["count"] += 1
            s["min"] = min(s["min"], v)
            s["max"] = max(s["max"], v)
            s["sum"] += v
            s["last"] = v

    import time

    if llm is None or not readings:
        return readings
    cooldown = params.get("interval_s", 300)
    now = time.monotonic()
    if now - state.get("last_call", 0.0) < cooldown:
        return readings
    state["last_call"] = now

    summary = {
        tag: {**s, "mean": round(s["sum"] / s["count"], 3)}
        for tag, s in stats.items()
    }
    state["stats"] = {}
    instruction = params.get(
        "prompt", "Summarize the state of these sensors and flag concerns."
    )
    text = await llm.generate(
        f"{instruction}\n\nSensor stats since last analysis (JSON): {summary}"
    )
    readings[-1]["ai_insight"] = text
    if str(params.get("raise_alarm", "false")).lower() == "true":
        readings[-1]["alarm"] = {
            "severity": "info",
            "message": text[:400],
            "threshold": 0.0,
        }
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
    "expression": expression,
    "anomaly_detect": anomaly_detect,
    "ai_analyze": ai_analyze,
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
    "expression": {
        "label": "Code / Expression",
        "description": "Safe Python expression: rewrite value and/or filter "
                       "readings. Names: value, tag_id, device_id, timestamp,"
                       " quality, unit",
        "params": [
            {"name": "expression", "type": "text",
             "description": "e.g. value * 1.8 + 32"},
            {"name": "where", "type": "text",
             "description": "keep readings where this is true, "
                            "e.g. value > 10"},
        ],
    },
    "anomaly_detect": {
        "label": "AI Anomaly Detect",
        "description": "Statistical anomaly detection (z-score + IQR) per "
                       "tag; attaches an alarm when anomalous",
        "params": [
            {"name": "zscore_threshold", "type": "number", "default": 3.0},
            {"name": "iqr_multiplier", "type": "number", "default": 1.5},
            {"name": "severity", "type": "select", "options": _SEVERITIES,
             "default": "medium"},
        ],
    },
    "ai_analyze": {
        "label": "AI Analyze (LLM)",
        "description": "Sends batch statistics to the LLM on a cooldown and "
                       "attaches the insight (optionally as an info alarm)",
        "params": [
            {"name": "prompt", "type": "text",
             "description": "what to analyze / look for"},
            {"name": "interval_s", "type": "number", "default": 300},
            {"name": "raise_alarm", "type": "select",
             "options": ["false", "true"], "default": "false"},
        ],
    },
}

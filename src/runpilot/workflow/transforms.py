"""Built-in workflow transforms."""

from __future__ import annotations

import math
import statistics
from collections import deque
from typing import Any

import structlog

log = structlog.get_logger()

# Starter template for python_code nodes — shown so users know the minimum to
# write. Plain item assignment: RestrictedPython blocks augmented subscript
# assignment (r["x"] *= 2). Imported by notebook.py + used as the schema default.
TRANSFORM_STUB = '''\
def transform(readings, state):
    """Custom workflow node.

    readings : list of dicts, each {tag_id, device_id, value, timestamp,
               quality, unit} for one batch.
    state    : dict that persists across batches (counters, buffers, ...).

    Return a list of dicts (usually the readings, transformed). Attach an
    alarm by setting r["alarm"] = {"severity": "high", "message": "..."}.
    """
    for r in readings:
        # r["value"] = r["value"] * 2
        pass
    return readings
'''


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


def _anomaly_stats_scan(
    r: dict[str, Any], value: float, params: dict[str, Any],
    state: dict[str, Any], severity: str,
) -> None:
    """Existing z-score + IQR path (also the isolation_forest fallback)."""
    from runpilot.ai.anomaly.detector import AnomalyDetector
    from runpilot.config.schema import AnomalyConfig

    detector = state.get("_detector")
    if detector is None:
        detector = AnomalyDetector(AnomalyConfig(
            zscore_threshold=params.get("zscore_threshold", 3.0),
            iqr_multiplier=params.get("iqr_multiplier", 1.5),
        ))
        state["_detector"] = detector
    ts = r.get("timestamp") or 0
    results = detector.detect(r["tag_id"], value, float(ts))
    hits = [res for res in results if res.is_anomaly]
    if hits:
        worst = max(hits, key=lambda res: res.score)
        r["anomaly_score"] = round(worst.score, 3)
        r["alarm"] = {
            "severity": severity,
            "category": "anomaly",
            "message": (
                f"Anomaly on {r['tag_id']}: value {value} "
                f"({worst.detector} score {worst.score:.2f})"
            ),
            "threshold": params.get("zscore_threshold", 3.0),
        }


def _anomaly_iforest_scan(
    r: dict[str, Any], value: float, params: dict[str, Any],
    state: dict[str, Any], severity: str,
) -> bool:
    """Isolation Forest path. Returns True when the reading was scored;
    False means the caller should fall back to the stats path (sklearn
    missing, or fewer than 100 samples buffered for the tag)."""
    if state.get("_iforest_unavailable"):
        return False
    try:
        from sklearn.ensemble import IsolationForest
    except ImportError:
        state["_iforest_unavailable"] = True  # log once, don't spam
        log.warning(
            "sklearn not installed; anomaly_detect falling back to stats",
            transform="anomaly_detect",
        )
        return False
    tid = r["tag_id"]
    buf = state.setdefault("_iforest_buf", {}).setdefault(
        tid, deque(maxlen=500)
    )
    buf.append(value)
    if len(buf) < 100:
        return False
    models = state.setdefault("_iforest_model", {})
    since = state.setdefault("_iforest_since_fit", {})
    since[tid] = since.get(tid, 0) + 1
    model = models.get(tid)
    if model is None or since[tid] >= int(params.get("refit_every", 100)):
        model = IsolationForest(contamination=0.02, random_state=0)
        model.fit([[x] for x in buf])
        models[tid] = model
        since[tid] = 0
    if model.predict([[value]])[0] == -1:
        score = float(-model.decision_function([[value]])[0])
        r["anomaly_score"] = round(score, 3)
        r["alarm"] = {
            "severity": severity,
            "category": "anomaly",
            "message": (
                f"Anomaly on {tid}: value {value} "
                f"(isolation_forest score {score:.2f})"
            ),
            "threshold": 0.0,
        }
    return True


async def anomaly_detect(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    """Anomaly node — z-score + IQR stats, or Isolation Forest (sklearn)."""
    state = params.setdefault("_state", {})
    severity = params.get("severity", "medium")
    use_iforest = params.get("method", "stats") == "isolation_forest"
    for r in readings:
        value = r.get("value")
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        v = float(value)
        if use_iforest and _anomaly_iforest_scan(r, v, params, state, severity):
            continue
        _anomaly_stats_scan(r, v, params, state, severity)
    return readings


# Shewhart control-chart constants (A2, D3, D4) for subgroup sizes 2..10.
# Standard 3-sigma table per ASTM E2587 / Montgomery, "Introduction to
# Statistical Quality Control", Appendix VI.
_SPC_CONSTANTS: dict[int, tuple[float, float, float]] = {
    2: (1.880, 0.0, 3.267),
    3: (1.023, 0.0, 2.574),
    4: (0.729, 0.0, 2.282),
    5: (0.577, 0.0, 2.114),
    6: (0.483, 0.0, 2.004),
    7: (0.419, 0.076, 1.924),
    8: (0.373, 0.136, 1.864),
    9: (0.337, 0.184, 1.816),
    10: (0.308, 0.223, 1.777),
}

_SPC_MIN_SUBGROUPS = 8  # trailing subgroups needed before limits are trusted


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


async def spc_xbar_r(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    """X-bar/R control chart per tag. Buffers readings into subgroups;
    alarms when a completed subgroup's mean or range breaches the control
    limits derived from trailing subgroups. Western Electric run rules
    are deferred."""
    n = max(2, min(10, int(params.get("subgroup_size", 5))))
    scale = params.get("sigma_limit", 3.0) / 3.0  # A2/D3/D4 are 3-sigma
    severity = params.get("severity", "medium")
    a2, d3, d4 = _SPC_CONSTANTS[n]
    state = params.setdefault("_state", {})
    for r in readings:
        if not _is_number(r.get("value")):
            continue
        tid = r["tag_id"]
        ts = state.setdefault(tid, {
            "buf": [],
            "means": deque(maxlen=50),
            "ranges": deque(maxlen=50),
        })
        ts["buf"].append(float(r["value"]))
        if len(ts["buf"]) < n:
            continue
        xbar = sum(ts["buf"]) / n
        rng = max(ts["buf"]) - min(ts["buf"])
        ts["buf"].clear()
        means, ranges = ts["means"], ts["ranges"]
        if len(means) >= _SPC_MIN_SUBGROUPS:
            grand = sum(means) / len(means)
            rbar = sum(ranges) / len(ranges)
            ucl_x = grand + scale * a2 * rbar
            lcl_x = grand - scale * a2 * rbar
            ucl_r = rbar + scale * (d4 - 1.0) * rbar
            lcl_r = max(0.0, rbar - scale * (1.0 - d3) * rbar)
            r["spc"] = {
                "xbar": round(xbar, 3),
                "r": round(rng, 3),
                "ucl_x": round(ucl_x, 3),
                "lcl_x": round(lcl_x, 3),
                "ucl_r": round(ucl_r, 3),
            }
            if xbar > ucl_x or xbar < lcl_x:
                r["alarm"] = {
                    "severity": severity,
                    "message": (
                        f"SPC X-bar breach on {tid}: mean {xbar:.3f} "
                        f"outside [{lcl_x:.3f}, {ucl_x:.3f}]"
                    ),
                    "threshold": ucl_x if xbar > ucl_x else lcl_x,
                }
            elif rng > ucl_r or rng < lcl_r:
                r["alarm"] = {
                    "severity": severity,
                    "message": (
                        f"SPC R breach on {tid}: range {rng:.3f} "
                        f"outside [{lcl_r:.3f}, {ucl_r:.3f}]"
                    ),
                    "threshold": ucl_r if rng > ucl_r else lcl_r,
                }
        means.append(xbar)
        ranges.append(rng)
    return readings


async def spc_ewma(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    """EWMA control chart per tag — catches slow drifts that per-sample
    thresholds miss. Limits use the asymptotic EWMA sigma derived from
    the running mean/std of the raw values (20-sample warmup)."""
    lam = float(params.get("lambda", 0.2))
    sigma_limit = params.get("sigma_limit", 3.0)
    severity = params.get("severity", "medium")
    state = params.setdefault("_state", {})
    for r in readings:
        if not _is_number(r.get("value")):
            continue
        x = float(r["value"])
        tid = r["tag_id"]
        ts = state.setdefault(tid, {"z": x, "n": 0, "mean": 0.0, "m2": 0.0})
        ts["z"] = lam * x + (1.0 - lam) * ts["z"]
        # Welford running mean/variance of the raw values
        ts["n"] += 1
        delta = x - ts["mean"]
        ts["mean"] += delta / ts["n"]
        ts["m2"] += delta * (x - ts["mean"])
        r["ewma"] = round(ts["z"], 3)
        if ts["n"] < 20:  # warmup
            continue
        std = math.sqrt(ts["m2"] / (ts["n"] - 1))
        if std == 0:
            continue
        half_width = sigma_limit * std * math.sqrt(lam / (2.0 - lam))
        ucl = ts["mean"] + half_width
        lcl = ts["mean"] - half_width
        if ts["z"] > ucl or ts["z"] < lcl:
            r["alarm"] = {
                "severity": severity,
                "message": (
                    f"EWMA drift on {tid}: ewma {ts['z']:.3f} "
                    f"outside [{lcl:.3f}, {ucl:.3f}]"
                ),
                "threshold": ucl if ts["z"] > ucl else lcl,
            }
    return readings


async def spc_cpk(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    """Rolling process capability per tag. Computes Cp/Cpk against the
    spec limits over a sliding window (population sigma) and alarms when
    Cpk falls below min_cpk."""
    usl = float(params["usl"])
    lsl = float(params["lsl"])
    window = int(params.get("window", 100))
    min_cpk = params.get("min_cpk", 1.33)
    severity = params.get("severity", "medium")
    state = params.setdefault("_state", {})
    latest: dict[str, dict[str, Any]] = {}
    for r in readings:
        if not _is_number(r.get("value")):
            continue
        buf = state.setdefault(r["tag_id"], deque(maxlen=window))
        buf.append(float(r["value"]))
        latest[r["tag_id"]] = r
    for tid, r in latest.items():
        buf = state[tid]
        if len(buf) < 30:
            continue
        mu = statistics.fmean(buf)
        sigma = statistics.pstdev(buf, mu)
        if sigma == 0:
            continue
        cp = (usl - lsl) / (6.0 * sigma)
        cpk = min(usl - mu, mu - lsl) / (3.0 * sigma)
        r["cp"] = round(cp, 3)
        r["cpk"] = round(cpk, 3)
        if cpk < min_cpk:
            r["alarm"] = {
                "severity": severity,
                "message": (
                    f"Capability low on {tid}: Cpk {cpk:.3f} "
                    f"below minimum {min_cpk}"
                ),
                "threshold": min_cpk,
            }
    return readings


_CODE_ALLOWED_MODULES = {
    "math", "statistics", "json", "datetime", "time", "re",
    "collections", "itertools", "functools",
}
_CODE_MAX_OUTPUT = 10_000


def _code_import(name, *args, **kwargs):
    import importlib

    if name.split(".")[0] not in _CODE_ALLOWED_MODULES:
        raise ImportError(
            f"import of {name!r} not allowed in python_code nodes "
            f"(allowed: {', '.join(sorted(_CODE_ALLOWED_MODULES))})"
        )
    return importlib.import_module(name)


_INPLACE_OPS = {
    "+=": lambda x, y: x + y, "-=": lambda x, y: x - y,
    "*=": lambda x, y: x * y, "/=": lambda x, y: x / y,
    "//=": lambda x, y: x // y, "%=": lambda x, y: x % y,
    "**=": lambda x, y: x ** y,
}


def compile_user_code(src: str):
    """Compile user code under RestrictedPython; returns transform fn.

    Contract: the code must define `def transform(readings, state)`
    returning list[dict].
    """
    from RestrictedPython import compile_restricted, safe_builtins
    from RestrictedPython.Eval import (
        default_guarded_getitem,
        default_guarded_getiter,
    )
    from RestrictedPython.Guards import (
        full_write_guard,
        guarded_iter_unpack_sequence,
        safer_getattr,
    )

    code_obj = compile_restricted(src, "<python_code>", "exec")
    builtins = dict(safe_builtins)
    builtins.update({
        "list": list, "dict": dict, "set": set, "tuple": tuple,
        "min": min, "max": max, "sum": sum, "sorted": sorted,
        "enumerate": enumerate, "reversed": reversed, "any": any,
        "all": all, "zip": zip, "map": map, "filter": filter,
        "__import__": _code_import,
    })
    env = {
        "__builtins__": builtins,
        "__metaclass__": type,
        "__name__": "python_code",
        "_getattr_": safer_getattr,
        "_getitem_": default_guarded_getitem,
        "_getiter_": default_guarded_getiter,
        "_iter_unpack_sequence_": guarded_iter_unpack_sequence,
        "_write_": full_write_guard,
        "_inplacevar_": lambda op, x, y: _INPLACE_OPS[op](x, y),
        "_print_": lambda *a: None,  # print is a no-op in nodes
    }
    exec(code_obj, env)  # noqa: S102 — restricted bytecode, guarded env
    fn = env.get("transform")
    if not callable(fn):
        raise ValueError("code must define: def transform(readings, state)")
    return fn


async def python_code(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    """Custom code node — RestrictedPython sandbox, wall-clock bounded.

    # ponytail: a guardrail against accidents, not a jail — deploys are
    # RBAC-gated and security.custom_code_enabled is the kill-switch.
    # The timeout abandons (not kills) a runaway thread; process-level
    # isolation is the upgrade path if untrusted authors ever matter.
    """
    import asyncio

    src = params.get("code", "")
    if not src.strip():
        return readings
    state = params.setdefault("_state", {})
    cache_key = hash(src)
    if state.get("_code_key") != cache_key:
        state["_fn"] = compile_user_code(src)
        state["_code_key"] = cache_key
        state.setdefault("user", {})
    timeout = float(params.get("timeout_s", 5.0))
    out = await asyncio.wait_for(
        asyncio.to_thread(state["_fn"], readings, state["user"]),
        timeout=timeout,
    )
    if not isinstance(out, list) or not all(isinstance(r, dict) for r in out):
        raise ValueError("transform() must return list[dict]")
    return out[:_CODE_MAX_OUTPUT]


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


# Orchestration: recursion guard shared across nested run_workflow calls in
# one execution (a ContextVar is per-async-task, so parallel branches each
# carry their own depth). Deploy-time cycle detection is the primary guard;
# this is the runtime backstop.
_WF_DEPTH: Any = __import__("contextvars").ContextVar("wf_depth", default=0)
_MAX_WF_DEPTH = 8


async def run_workflow(
    readings: list[dict[str, Any]], params: dict[str, Any]
) -> list[dict[str, Any]]:
    """Invoke another workflow's transform chain on these readings and return
    its output — the primitive for orchestration. Chain nodes for series,
    branch them for parallel. Only the referenced workflow's *transforms*
    run; routing to sinks stays with the calling workflow's destinations.

    The engine deep-copies its input, so parallel branches sharing readings
    don't interfere.
    """
    services = params.get("_services") or {}
    provider = services.get("workflows")
    wf_id = params.get("workflow")
    if not provider or not wf_id:
        return readings
    depth = _WF_DEPTH.get()
    if depth >= _MAX_WF_DEPTH:
        log.warning("run_workflow.max_depth", workflow=wf_id, depth=depth)
        return readings
    engine = provider.get(wf_id)
    if engine is None:
        log.warning("run_workflow.unknown", workflow=wf_id)
        return readings
    token = _WF_DEPTH.set(depth + 1)
    try:
        return await engine.execute(readings)
    finally:
        _WF_DEPTH.reset(token)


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
    "python_code": python_code,
    "spc_xbar_r": spc_xbar_r,
    "spc_ewma": spc_ewma,
    "spc_cpk": spc_cpk,
    "run_workflow": run_workflow,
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
            {"name": "method", "type": "select",
             "options": ["stats", "isolation_forest"], "default": "stats"},
            {"name": "zscore_threshold", "type": "number", "default": 3.0},
            {"name": "iqr_multiplier", "type": "number", "default": 1.5},
            {"name": "refit_every", "type": "number", "default": 100,
             "description": "isolation_forest: refit after this many samples"},
            {"name": "severity", "type": "select", "options": _SEVERITIES,
             "default": "medium"},
        ],
    },
    "spc_xbar_r": {
        "label": "SPC X-bar/R",
        "description": "Shewhart X-bar/R control chart per tag; alarms when "
                       "a subgroup mean or range breaches control limits "
                       "(Western Electric run rules deferred)",
        "params": [
            {"name": "subgroup_size", "type": "number", "default": 5},
            {"name": "sigma_limit", "type": "number", "default": 3.0},
            {"name": "severity", "type": "select", "options": _SEVERITIES,
             "default": "medium"},
        ],
    },
    "spc_ewma": {
        "label": "SPC EWMA Drift",
        "description": "EWMA control chart per tag; catches slow drifts "
                       "that per-sample thresholds miss",
        "params": [
            {"name": "lambda", "type": "number", "default": 0.2},
            {"name": "sigma_limit", "type": "number", "default": 3.0},
            {"name": "severity", "type": "select", "options": _SEVERITIES,
             "default": "medium"},
        ],
    },
    "spc_cpk": {
        "label": "SPC Capability (Cp/Cpk)",
        "description": "Rolling Cp/Cpk against spec limits per tag; alarms "
                       "when Cpk drops below min_cpk",
        "params": [
            {"name": "usl", "type": "number", "required": True},
            {"name": "lsl", "type": "number", "required": True},
            {"name": "window", "type": "number", "default": 100},
            {"name": "min_cpk", "type": "number", "default": 1.33},
            {"name": "severity", "type": "select", "options": _SEVERITIES,
             "default": "medium"},
        ],
    },
    "python_code": {
        "label": "Custom Code (Python)",
        "description": "Full custom logic: define transform(readings, state)"
                       " -> list[dict]. Sandboxed; imports limited to math, "
                       "statistics, json, datetime, time, re, collections, "
                       "itertools, functools. state persists across batches.",
        "params": [
            {"name": "code", "type": "code", "default": TRANSFORM_STUB,
             "description": "def transform(readings, state): ..."},
            {"name": "timeout_s", "type": "number", "default": 5},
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
    "run_workflow": {
        "label": "Run Workflow",
        "description": "Invoke another workflow's transform chain on these "
                       "readings — chain nodes in series or branch them for "
                       "parallel orchestration",
        "params": [
            {"name": "workflow", "type": "workflow_ref", "required": True,
             "description": "the sub-workflow to invoke"},
        ],
    },
}

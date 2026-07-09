"""Tests for the SPC transforms and the Isolation Forest anomaly option."""

from __future__ import annotations

import random
import sys

import pytest

from runpilot.workflow.transforms import (
    anomaly_detect,
    spc_cpk,
    spc_ewma,
    spc_xbar_r,
)


def _readings(values, tag="t1"):
    return [
        {"tag_id": tag, "value": float(v), "timestamp": float(i)}
        for i, v in enumerate(values)
    ]


async def test_xbar_in_control_no_alarms():
    rng = random.Random(42)
    values = [rng.gauss(50, 1) for _ in range(100)]  # 20 subgroups of 5
    out = await spc_xbar_r(_readings(values), {"subgroup_size": 5})
    assert not any("alarm" in r for r in out)


async def test_xbar_mean_shift_alarms_with_spc_dict():
    rng = random.Random(7)
    values = [rng.gauss(50, 1) for _ in range(50)]  # 10 clean subgroups
    values += [rng.gauss(56, 1) for _ in range(10)]  # 6-sigma mean shift
    out = await spc_xbar_r(_readings(values), {"subgroup_size": 5})
    alarms = [r for r in out if "alarm" in r]
    assert alarms
    assert "X-bar" in alarms[0]["alarm"]["message"]
    spc = alarms[0]["spc"]
    assert set(spc) == {"xbar", "r", "ucl_x", "lcl_x", "ucl_r"}
    assert spc["xbar"] > spc["ucl_x"]


async def test_ewma_in_control_no_alarms():
    rng = random.Random(42)
    values = [rng.gauss(50, 1) for _ in range(100)]
    out = await spc_ewma(_readings(values), {})
    assert not any("alarm" in r for r in out)
    assert all("ewma" in r for r in out)


async def test_ewma_detects_drift_raw_threshold_misses():
    # deterministic +/-2 noise (baseline sigma = 2) around 50, then a slow
    # drift of +0.08 per sample that no single reading makes look extreme
    noise = [2.0 if i % 2 else -2.0 for i in range(300)]
    values = [50.0 + noise[i] for i in range(100)]
    values += [50.0 + 0.08 * k + noise[100 + k] for k in range(120)]
    out = await spc_ewma(_readings(values), {})
    first = next(i for i, r in enumerate(out) if "alarm" in r)
    assert "EWMA drift" in out[first]["alarm"]["message"]
    # a raw 3-sigma threshold on the baseline had not fired by that point
    raw_hi = 50.0 + 3 * 2.0
    assert all(r["value"] < raw_hi for r in out[: first + 1])


async def test_cpk_exact_hand_computed():
    # mean 50, population sigma exactly 2
    values = [48.0, 52.0] * 15
    out = await spc_cpk(_readings(values), {"usl": 59, "lsl": 38})
    r = out[-1]
    assert r["cp"] == 1.75  # (59 - 38) / (6 * 2)
    assert r["cpk"] == 1.5  # min(59 - 50, 50 - 38) / (3 * 2)
    assert "alarm" not in r  # 1.5 >= default min_cpk 1.33


async def test_cpk_below_min_alarms():
    values = [48.0, 52.0] * 15
    out = await spc_cpk(_readings(values), {"usl": 53, "lsl": 47})
    r = out[-1]
    assert r["cp"] == 0.5
    assert r["cpk"] == 0.5
    assert "alarm" in r
    assert "0.5" in r["alarm"]["message"]


async def test_cpk_sigma_zero_no_crash():
    out = await spc_cpk(_readings([50.0] * 40), {"usl": 51, "lsl": 49})
    assert not any("alarm" in r for r in out)
    assert not any("cpk" in r for r in out)


async def test_isolation_forest_flags_outlier():
    pytest.importorskip("sklearn")
    rng = random.Random(3)
    values = [rng.gauss(50, 1) for _ in range(110)] + [70.0]
    out = await anomaly_detect(
        _readings(values), {"method": "isolation_forest"}
    )
    last = out[-1]
    assert "alarm" in last
    assert "isolation_forest" in last["alarm"]["message"]
    assert last["anomaly_score"] > 0


async def test_isolation_forest_falls_back_to_stats(monkeypatch):
    # simulate sklearn being uninstalled: None in sys.modules makes
    # `from sklearn.ensemble import ...` raise ImportError
    monkeypatch.setitem(sys.modules, "sklearn.ensemble", None)
    rng = random.Random(5)
    values = [rng.gauss(50, 1) for _ in range(30)] + [100.0]
    params = {"method": "isolation_forest"}
    out = await anomaly_detect(_readings(values), params)
    last = out[-1]
    assert "alarm" in last  # the stats fallback still fires
    assert "isolation_forest" not in last["alarm"]["message"]
    assert params["_state"]["_iforest_unavailable"] is True

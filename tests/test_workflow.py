"""Tests for workflow engine and transforms."""

from __future__ import annotations

import pytest

from runpilot.config.schema import WorkflowConfig, WorkflowTransformConfig
from runpilot.workflow.engine import WorkflowEngine
from runpilot.workflow.transforms import (
    TRANSFORM_REGISTRY,
    aggregate,
    deadband_filter,
    interpolate,
    rate_of_change,
    rename,
    rolling_average,
    threshold_check,
    unit_convert,
)


def _readings(values, tag="t1"):
    return [
        {"tag_id": tag, "value": v, "timestamp": float(i)}
        for i, v in enumerate(values)
    ]


@pytest.mark.asyncio
async def test_unit_convert():
    r = await unit_convert(_readings([10, 20]), {"factor": 1.8, "offset": 32})
    assert r[0]["value"] == pytest.approx(50.0)
    assert r[1]["value"] == pytest.approx(68.0)


@pytest.mark.asyncio
async def test_deadband_filter():
    params = {"deadband": 5.0}
    r = await deadband_filter(_readings([10, 12, 16, 17, 22]), params)
    assert len(r) == 3
    assert [x["value"] for x in r] == [10, 16, 22]


@pytest.mark.asyncio
async def test_rolling_average():
    params = {"window_size": 3}
    r = await rolling_average(_readings([10, 20, 30, 40]), params)
    assert r[2]["value"] == pytest.approx(20.0)
    assert r[3]["value"] == pytest.approx(30.0)


@pytest.mark.asyncio
async def test_aggregate():
    r = await aggregate(_readings([10, 20, 30]), {})
    assert len(r) == 1
    assert r[0]["min"] == 10
    assert r[0]["max"] == 30
    assert r[0]["mean"] == pytest.approx(20.0)
    assert r[0]["count"] == 3


@pytest.mark.asyncio
async def test_aggregate_empty():
    r = await aggregate([], {})
    assert r == []


@pytest.mark.asyncio
async def test_threshold_check():
    r = await threshold_check(
        _readings([5, 15, 25]),
        {"lo": 10, "hi": 20, "severity": "high"},
    )
    assert "alarm" in r[0]
    assert "alarm" not in r[1]
    assert "alarm" in r[2]
    assert r[0]["alarm"]["severity"] == "high"


@pytest.mark.asyncio
async def test_rate_of_change():
    readings = [
        {"tag_id": "t1", "value": 10, "timestamp": 1.0},
        {"tag_id": "t1", "value": 20, "timestamp": 2.0},
        {"tag_id": "t1", "value": 100, "timestamp": 3.0},
    ]
    params = {"max_rate": 50.0}
    r = await rate_of_change(readings, params)
    assert "alarm" not in r[1]
    assert "alarm" in r[2]


@pytest.mark.asyncio
async def test_interpolate():
    r = await interpolate(_readings([1, 2, 3]), {"max_gap_s": 60})
    assert len(r) == 3


@pytest.mark.asyncio
async def test_rename():
    r = await rename(_readings([1, 2], tag="old"), {"mapping": {"old": "new"}})
    assert all(x["tag_id"] == "new" for x in r)


def test_registry_has_all():
    assert len(TRANSFORM_REGISTRY) == 15
    for name in [
        "unit_convert", "deadband_filter", "rolling_average", "aggregate",
        "threshold_check", "rate_of_change", "interpolate", "rename",
        "expression", "anomaly_detect", "ai_analyze", "python_code",
        "spc_xbar_r", "spc_ewma", "spc_cpk",
    ]:
        assert name in TRANSFORM_REGISTRY


@pytest.mark.asyncio
async def test_workflow_execute():
    cfg = WorkflowConfig(
        id="wf1",
        name="test",
        sources=["source"],
        transforms=[
            WorkflowTransformConfig(
                id="t1", type="unit_convert",
                params={"factor": 2, "offset": 0},
            ),
            WorkflowTransformConfig(
                id="t2", type="threshold_check",
                params={"lo": 0, "hi": 30}, inputs=["t1"],
            ),
        ],
    )
    engine = WorkflowEngine(cfg)
    result = await engine.execute(_readings([10, 20]))
    assert result[0]["value"] == 20
    assert "alarm" not in result[0]
    assert result[1]["value"] == 40
    assert "alarm" in result[1]


@pytest.mark.asyncio
async def test_workflow_cycle_detection():
    with pytest.raises(ValueError, match="Cycle"):
        WorkflowEngine(
            WorkflowConfig(
                id="wf", name="cycle",
                transforms=[
                    WorkflowTransformConfig(id="a", type="unit_convert", inputs=["b"]),
                    WorkflowTransformConfig(id="b", type="unit_convert", inputs=["a"]),
                ],
            )
        )


@pytest.mark.asyncio
async def test_workflow_error_policy_skip():
    cfg = WorkflowConfig(
        id="wf", name="skip",
        error_policy="skip_and_log",
        transforms=[
            WorkflowTransformConfig(id="t1", type="nonexistent_transform"),
            WorkflowTransformConfig(
                id="t2", type="unit_convert",
                params={"factor": 2, "offset": 0},
                inputs=["t1"],
            ),
        ],
    )
    engine = WorkflowEngine(cfg)
    result = await engine.execute(_readings([5]))
    assert len(result) > 0


@pytest.mark.asyncio
async def test_workflow_disabled():
    cfg = WorkflowConfig(id="wf", name="off", enabled=False, transforms=[])
    engine = WorkflowEngine(cfg)
    data = _readings([1])
    result = await engine.execute(data)
    assert result == data


@pytest.mark.asyncio
async def test_workflow_reload():
    cfg1 = WorkflowConfig(
        id="wf", name="v1",
        transforms=[WorkflowTransformConfig(
            id="t1", type="unit_convert",
            params={"factor": 2, "offset": 0},
        )],
    )
    engine = WorkflowEngine(cfg1)
    r1 = await engine.execute(_readings([10]))
    assert r1[0]["value"] == 20

    cfg2 = WorkflowConfig(
        id="wf", name="v2",
        transforms=[WorkflowTransformConfig(
            id="t1", type="unit_convert",
            params={"factor": 3, "offset": 0},
        )],
    )
    engine.reload(cfg2)
    r2 = await engine.execute(_readings([10]))
    assert r2[0]["value"] == 30


@pytest.mark.asyncio
async def test_workflow_start_stop():
    cfg = WorkflowConfig(id="wf", name="lc", transforms=[])
    engine = WorkflowEngine(cfg)
    assert not engine.running
    await engine.start()
    assert engine.running
    await engine.stop()
    assert not engine.running

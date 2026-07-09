"""Tests for the python_code sandboxed transform."""

from __future__ import annotations

import asyncio

import pytest

from runpilot.workflow.transforms import compile_user_code, python_code

READINGS = [
    {"tag_id": "temp", "value": 10.0, "unit": "C"},
    {"tag_id": "temp", "value": 30.0, "unit": "C"},
]


async def test_happy_path_transform():
    code = """
def transform(readings, state):
    out = []
    for r in readings:
        r["value"] = r["value"] * 2
        out.append(r)
    return out
"""
    params = {"code": code}
    out = await python_code([dict(r) for r in READINGS], params)
    assert [r["value"] for r in out] == [20.0, 60.0]


async def test_whitelisted_import_and_state():
    code = """
import math

def transform(readings, state):
    state["count"] = state.get("count", 0) + len(readings)
    for r in readings:
        r["sqrt"] = math.sqrt(r["value"])
    r0 = readings[0]
    r0["seen_total"] = state["count"]
    return readings
"""
    params = {"code": code}
    out1 = await python_code([dict(r) for r in READINGS], params)
    out2 = await python_code([dict(r) for r in READINGS], params)
    assert out1[0]["seen_total"] == 2
    assert out2[0]["seen_total"] == 4  # state persisted across batches
    assert out2[0]["sqrt"] == pytest.approx(10.0 ** 0.5)


async def test_blocked_import():
    code = """
import os

def transform(readings, state):
    return readings
"""
    with pytest.raises(ImportError, match="not allowed"):
        await python_code([dict(r) for r in READINGS], {"code": code})


async def test_blocked_open_and_dunder():
    with pytest.raises(Exception):
        await python_code(
            [dict(r) for r in READINGS],
            {"code": "def transform(readings, state):\n"
                     "    open('/etc/passwd')\n    return readings"},
        )
    # dunder access is rejected at compile time by RestrictedPython
    with pytest.raises(SyntaxError):
        compile_user_code(
            "def transform(readings, state):\n"
            "    return readings.__class__.__mro__"
        )


async def test_timeout_enforced():
    # the loop checks state so the abandoned thread can be released after
    # the timeout fires — a true `while True` would block pytest exit
    # (to_thread threads are joined at interpreter shutdown)
    code = """
def transform(readings, state):
    while state.get("run", True):
        pass
    return readings
"""
    params = {"code": code, "timeout_s": 0.2}
    with pytest.raises(asyncio.TimeoutError):
        await python_code([dict(r) for r in READINGS], params)
    params["_state"]["user"]["run"] = False  # release the thread
    await asyncio.sleep(0.05)


async def test_must_return_list_of_dicts():
    with pytest.raises(ValueError, match="list\\[dict\\]"):
        await python_code(
            [dict(r) for r in READINGS],
            {"code": "def transform(readings, state):\n    return 42"},
        )


def test_missing_transform_fn_rejected():
    with pytest.raises(ValueError, match="must define"):
        compile_user_code("x = 1")


async def test_empty_code_passthrough():
    out = await python_code([dict(r) for r in READINGS], {"code": "  "})
    assert out == READINGS

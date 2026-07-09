"""Tests for the code repository + sandboxed notebook runner."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from runpilot.api.app import create_app
from runpilot.config.schema import Role, RunPilotConfig
from runpilot.db.sqlite import AssetDB
from runpilot.db.timeseries import TimeSeriesDB
from runpilot.security.audit import AuditLog
from runpilot.security.auth import AuthDB
from runpilot.workflow.notebook import NotebookSessions, run_cell
from tests.test_api import _reopen_mt

# ── sandbox runner ──────────────────────────────────────────────────

async def _run(src, ns=None, sessions=None):
    sessions = sessions or NotebookSessions()
    s = sessions.get("s", lambda: {"sample": [{"tag_id": "t", "value": 10.0,
                                               "unit": "celsius"}]})
    async with s["lock"]:
        return await run_cell(src, s["ns"]), s


async def test_print_and_result_echo():
    (r, _) = await _run("print('hi', 3)\n5 + 5")
    assert r["stdout"] == "hi 3\n"
    assert r["result"] == 10 and r["result_kind"] == "scalar"


async def test_cross_cell_state_and_sample_helper():
    sessions = NotebookSessions()
    (r1, s) = await _run("x = sum(r['value'] for r in sample)", sessions=sessions)
    async with s["lock"]:
        r2 = await run_cell("x * 2", s["ns"])
    assert r2["result"] == 20.0  # x persisted across cells


async def test_table_result_kind():
    (r, _) = await _run("[{'v': i} for i in range(3)]")
    assert r["result_kind"] == "table"
    assert r["result"] == [{"v": 0}, {"v": 1}, {"v": 2}]


async def test_transform_definition_runs():
    src = ("def transform(readings, state):\n"
           "    for r in readings:\n"
           "        r['value'] = r['value'] * 2\n"
           "    return readings\n"
           "transform([dict(r) for r in sample], {})")
    (r, _) = await _run(src)
    assert r["result"][0]["value"] == 20.0


async def test_import_blocked():
    (r, _) = await _run("import os")
    assert "not allowed" in r["error"]


async def test_dunder_traversal_blocked():
    (r, _) = await _run("(1).__class__.__bases__")
    assert r["error"] is not None  # RestrictedPython rejects it


async def test_error_is_captured_not_raised():
    (r, _) = await _run("1 / 0")
    assert "ZeroDivisionError" in r["error"]
    assert r["result"] is None


async def test_print_buffer_resets_per_cell():
    sessions = NotebookSessions()
    (r1, s) = await _run("print('first')", sessions=sessions)
    async with s["lock"]:
        r2 = await run_cell("2 + 2", s["ns"])
    assert r2["stdout"] == ""  # not carrying 'first'


# ── repository API ──────────────────────────────────────────────────

@pytest.fixture()
def code_client(tmp_path):
    config = RunPilotConfig.model_validate({"security": {"auth_enabled": True}})
    asset_db = AssetDB(tmp_path / "assets.db")
    asset_db.connect()
    asset_db._conn = _reopen_mt(asset_db._conn, asset_db.db_path)
    ts_db = TimeSeriesDB(tmp_path / "ts.duckdb")
    ts_db.connect()
    auth_db = AuthDB(tmp_path / "auth.db", session_ttl_s=3600)
    auth_db.connect()
    auth_db._conn = _reopen_mt(auth_db._conn, auth_db.db_path)
    audit = AuditLog(tmp_path / "audit.db")
    audit.connect()
    audit._conn = _reopen_mt(audit._conn, audit.db_path)
    auth_db.create_user("eng", "engineer12345!", Role.engineer)
    auth_db.create_user("view", "viewer1234567!", Role.viewer)
    app = create_app(config, asset_db, ts_db, auth_db, audit)
    client = TestClient(app)
    yield client, asset_db, audit
    for db in (asset_db, ts_db, auth_db, audit):
        db.close()


def _auth(client, user="eng", pw="engineer12345!"):
    token = client.post("/login", json={"username": user, "password": pw}) \
        .json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_module_crud_and_audit(code_client):
    client, asset_db, audit = code_client
    h = _auth(client)
    mod = {"name": "Scaler", "description": "x2",
           "code": "def transform(readings, state):\n    return readings",
           "cells": [{"id": "c1", "source": "1+1"}]}
    assert client.put("/api/code/my-scaler", json={"config": mod},
                      headers=h).status_code == 200
    listed = client.get("/api/code", headers=h).json()["modules"]
    assert listed[0]["id"] == "my-scaler" and listed[0]["lines"] >= 1
    got = client.get("/api/code/my-scaler", headers=h).json()
    assert got["cells"][0]["source"] == "1+1"
    assert any(e.action == "code_module_save" for e in audit.query())
    assert client.delete("/api/code/my-scaler", headers=h).status_code == 200
    assert client.get("/api/code/my-scaler", headers=h).status_code == 404


def test_module_rbac_and_slug(code_client):
    client, *_ = code_client
    hv = _auth(client, "view", "viewer1234567!")
    # viewer can read, not write
    assert client.get("/api/code", headers=hv).status_code == 200
    assert client.put("/api/code/x", json={"config": {"name": "n"}},
                      headers=hv).status_code == 403
    h = _auth(client)
    assert client.put("/api/code/Bad Id", json={"config": {"name": "n"}},
                      headers=h).status_code == 400


def test_stub_endpoint(code_client):
    client, *_ = code_client
    r = client.get("/api/code/stub", headers=_auth(client, "view",
                                                   "viewer1234567!"))
    assert "def transform(readings, state)" in r.json()["stub"]


def test_run_endpoint(code_client):
    client, *_ = code_client
    h = _auth(client)
    r = client.post("/api/code/run", json={
        "session_id": "abc", "source": "print('x')\nsum(r['value'] for r in sample)",
    }, headers=h)
    assert r.status_code == 200
    assert r.json()["stdout"] == "x\n"
    assert isinstance(r.json()["result"], (int, float))
    # session persists across calls
    client.post("/api/code/run", json={"session_id": "abc", "source": "y = 99"},
                headers=h)
    r2 = client.post("/api/code/run", json={"session_id": "abc", "source": "y"},
                     headers=h)
    assert r2.json()["result"] == 99
    # reset clears it
    r3 = client.post("/api/code/run", json={"session_id": "abc", "source": "y",
                                            "reset": True}, headers=h)
    assert r3.json()["error"] is not None  # NameError after reset
    # viewer cannot run code
    assert client.post("/api/code/run", json={"session_id": "z", "source": "1"},
                       headers=_auth(client, "view", "viewer1234567!")
                       ).status_code == 403


def test_python_code_schema_has_stub_default(code_client):
    client, *_ = code_client
    tf = client.get("/api/workflows/transforms", headers=_auth(client)).json()
    pc = next(t for t in tf["transforms"] if t["type"] == "python_code")
    code_param = next(p for p in pc["params"] if p["name"] == "code")
    assert "def transform" in code_param["default"]


# ── .ipynb export / import + markdown cells ─────────────────────────

def test_ipynb_roundtrip_pure():
    from runpilot.config.schema import CodeCell
    from runpilot.workflow.ipynb import from_ipynb, to_ipynb

    cells = [
        CodeCell(id="a", source="# Intro\nSome **text**.", cell_type="markdown"),
        CodeCell(id="b", source="x = 1\nx + 1", cell_type="code"),
    ]
    nb = to_ipynb(cells, "My Notebook")
    assert nb["nbformat"] == 4
    assert nb["cells"][0]["cell_type"] == "markdown"
    assert nb["cells"][1]["cell_type"] == "code"
    assert nb["cells"][1]["outputs"] == []            # valid nbformat code cell
    assert "execution_count" in nb["cells"][1]
    assert nb["metadata"]["kernelspec"]["name"] == "python3"
    # source stored as list-of-lines; round-trips back to the same text
    back = from_ipynb(nb)
    assert back[0]["cell_type"] == "markdown"
    assert back[0]["source"] == "# Intro\nSome **text**."
    assert back[1]["source"] == "x = 1\nx + 1"


def test_ipynb_accepts_string_source_and_raw():
    from runpilot.workflow.ipynb import from_ipynb

    nb = {"cells": [
        {"cell_type": "code", "source": "print(1)"},          # str source
        {"cell_type": "markdown", "source": ["a\n", "b"]},     # list source
        {"cell_type": "raw", "source": "raw text"},            # → markdown
    ]}
    cells = from_ipynb(nb)
    assert cells[0]["source"] == "print(1)" and cells[0]["cell_type"] == "code"
    assert cells[1]["source"] == "a\nb"
    assert cells[2]["cell_type"] == "markdown"


def test_ipynb_rejects_non_notebook():
    from runpilot.workflow.ipynb import from_ipynb

    with pytest.raises(ValueError, match="not a Jupyter notebook"):
        from_ipynb({"foo": "bar"})


def test_export_endpoint(code_client):
    client, *_ = code_client
    h = _auth(client)
    client.put("/api/code/nb1", json={"config": {
        "name": "NB One",
        "cells": [{"id": "c1", "source": "## Title", "cell_type": "markdown"},
                  {"id": "c2", "source": "1+1", "cell_type": "code"}],
    }}, headers=h)
    r = client.get("/api/code/nb1/ipynb", headers=h)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/x-ipynb+json")
    assert "nb1.ipynb" in r.headers["content-disposition"]
    import json as _json
    nb = _json.loads(r.text)
    assert nb["nbformat"] == 4 and len(nb["cells"]) == 2


def test_import_endpoint(code_client):
    client, *_ = code_client
    h = _auth(client)
    nb = {"cells": [
        {"cell_type": "markdown", "source": "# Hi"},
        {"cell_type": "code", "source": "print('x')"},
    ], "metadata": {"runpilot": {"name": "Imported"}}, "nbformat": 4}
    r = client.post("/api/code/import", json={"ipynb": nb}, headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "Imported"
    assert [c["cell_type"] for c in body["cells"]] == ["markdown", "code"]
    # garbage rejected
    assert client.post("/api/code/import", json={"ipynb": {"x": 1}},
                       headers=h).status_code == 400

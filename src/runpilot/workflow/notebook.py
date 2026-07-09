"""Sandboxed notebook cell runner — a Jupyter-style REPL that executes under
the *same* RestrictedPython rules as the python_code transform, so code that
runs in the notebook runs unchanged when deployed to a workflow.

Each notebook session keeps a persistent namespace (cross-cell state, like a
Colab kernel). Cells capture print() output and echo the trailing expression's
value (Jupyter-style). Imports are limited to the transform whitelist; dunder
traversal, file, and network access are blocked.

# ponytail: the per-cell timeout abandons (can't kill) a runaway thread — same
# ceiling as python_code. Fine for a trusted-engineer dev tool; process
# isolation is the upgrade path if untrusted authors ever matter.
"""

from __future__ import annotations

import ast
import asyncio
import time
import warnings
from typing import Any, Callable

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
from RestrictedPython.PrintCollector import PrintCollector

from runpilot.workflow.transforms import (
    _INPLACE_OPS,
    TRANSFORM_STUB,
    _code_import,
)

# RestrictedPython warns when a cell prints without reading `printed`; that's
# exactly our REPL usage (we read the collector ourselves), so silence it.
warnings.filterwarnings(
    "ignore", message="Line None: Prints, but never reads 'printed' variable."
)

__all__ = ["TRANSFORM_STUB", "run_cell", "new_namespace", "NotebookSessions"]

_MAX_TABLE_ROWS = 200
_MAX_TEXT = 4000

_NB_BUILTINS: dict[str, Any] = dict(safe_builtins)
_NB_BUILTINS.update({
    "list": list, "dict": dict, "set": set, "tuple": tuple, "range": range,
    "len": len, "min": min, "max": max, "sum": sum, "sorted": sorted,
    "enumerate": enumerate, "reversed": reversed, "any": any, "all": all,
    "zip": zip, "map": map, "filter": filter, "abs": abs, "round": round,
    "float": float, "int": int, "str": str, "bool": bool, "repr": repr,
    "__import__": _code_import,
})


def new_namespace(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    ns: dict[str, Any] = {
        "__builtins__": _NB_BUILTINS,
        "__metaclass__": type,
        "_print_": PrintCollector,
        "_getattr_": safer_getattr,
        "_getitem_": default_guarded_getitem,
        "_getiter_": default_guarded_getiter,
        "_iter_unpack_sequence_": guarded_iter_unpack_sequence,
        "_write_": full_write_guard,
        "_inplacevar_": lambda op, x, y: _INPLACE_OPS[op](x, y),
    }
    if extra:
        ns.update(extra)
    return ns


def _is_print(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "print"
    )


def _kind(v: Any) -> str:
    if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
        return "table"
    if isinstance(v, (dict, list, tuple)):
        return "json"
    if v is None or isinstance(v, (int, float, str, bool)):
        return "scalar"
    return "text"


def _serialize(v: Any) -> tuple[Any, str]:
    import json

    kind = _kind(v)
    if kind == "table":
        rows = v[:_MAX_TABLE_ROWS]
        try:
            json.dumps(rows)
            return rows, "table"
        except (TypeError, ValueError):
            return repr(v)[:_MAX_TEXT], "text"
    if kind == "json":
        try:
            json.dumps(v)
            return v, "json"
        except (TypeError, ValueError):
            return repr(v)[:_MAX_TEXT], "text"
    if kind == "scalar":
        return v, "scalar"
    return repr(v)[:_MAX_TEXT], "text"


def _run_sync(source: str, ns: dict[str, Any]) -> dict[str, Any]:
    ns.pop("_print", None)  # fresh output buffer per cell
    try:
        tree = ast.parse(source or "", "<cell>", "exec")
        result_expr = None
        if (
            tree.body
            and isinstance(tree.body[-1], ast.Expr)
            and not _is_print(tree.body[-1])
        ):
            result_expr = ast.Expression(tree.body.pop().value)
        body = ast.unparse(tree) if tree.body else "pass"
        exec(compile_restricted(body, "<cell>", "exec"), ns)  # noqa: S102
        stdout = ns["_print"]() if "_print" in ns else ""
        value: Any = None
        if result_expr is not None:
            value = eval(  # noqa: S307 — restricted bytecode, guarded env
                compile_restricted(ast.unparse(result_expr), "<cell>", "eval"),
                ns,
            )
        result, kind = _serialize(value)
        return {"stdout": stdout, "result": result, "result_kind": kind,
                "error": None}
    except Exception as exc:  # surface as a cell error, never 500
        return {"stdout": ns["_print"]() if "_print" in ns else "",
                "result": None, "result_kind": None,
                "error": f"{type(exc).__name__}: {exc}"}


async def run_cell(
    source: str, ns: dict[str, Any], timeout_s: float = 8.0
) -> dict[str, Any]:
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_run_sync, source, ns), timeout=timeout_s
        )
    except asyncio.TimeoutError:
        return {"stdout": "", "result": None, "result_kind": None,
                "error": f"timed out after {timeout_s:.0f}s"}


class NotebookSessions:
    """In-memory notebook kernels (persistent namespace per session), TTL'd.

    ponytail: process-local dict; a single-process app (DuckDB writer) has one,
    so this is the whole story. Scale-out would need a shared kernel service.
    """

    def __init__(self, ttl_s: float = 1800, max_sessions: int = 32) -> None:
        self._ttl = ttl_s
        self._max = max_sessions
        self._sessions: dict[str, dict[str, Any]] = {}

    def _purge(self, now: float) -> None:
        dead = [k for k, s in self._sessions.items() if now - s["last"] > self._ttl]
        for k in dead:
            self._sessions.pop(k, None)
        # cap total; evict oldest
        while len(self._sessions) > self._max:
            oldest = min(self._sessions, key=lambda k: self._sessions[k]["last"])
            self._sessions.pop(oldest, None)

    def _seed(self, seed_extra: Callable[[], dict[str, Any]] | None) -> dict:
        return {"ns": new_namespace(seed_extra() if seed_extra else None),
                "last": time.monotonic(), "lock": asyncio.Lock()}

    def get(
        self, session_id: str, seed_extra: Callable[[], dict[str, Any]] | None,
        reset: bool = False,
    ) -> dict[str, Any]:
        now = time.monotonic()
        self._purge(now)
        sess = self._sessions.get(session_id)
        if sess is None or reset:
            sess = self._seed(seed_extra)
            self._sessions[session_id] = sess
        sess["last"] = now
        return sess

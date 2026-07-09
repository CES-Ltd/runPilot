"""Convert RunPilot code modules ↔ Jupyter notebooks (nbformat v4).

The .ipynb we emit opens unchanged in Jupyter, JupyterLab, VS Code, and
Colab; the importer accepts any of their notebooks back. Code and markdown
cells round-trip; other cell types (raw) come in as markdown.
"""

from __future__ import annotations

from typing import Any

_NBFORMAT = 4
_NBFORMAT_MINOR = 5


def _source_lines(src: str) -> list[str]:
    # Jupyter stores source as a list of lines with trailing newlines kept
    # (the last line has no newline). splitlines(keepends=True) matches that.
    return src.splitlines(keepends=True) if src else []


def _cell_fields(cell: Any) -> tuple[str, str]:
    """(cell_type, source) from a CodeCell model or a plain dict."""
    if isinstance(cell, dict):
        ctype = cell.get("cell_type") or "code"
        src = cell.get("source") or ""
    else:
        ctype = getattr(cell, "cell_type", None) or "code"
        src = getattr(cell, "source", "") or ""
    return ("markdown" if ctype == "markdown" else "code"), src


def to_ipynb(cells: list[Any], name: str = "") -> dict[str, Any]:
    nb_cells: list[dict[str, Any]] = []
    for cell in cells:
        ctype, src = _cell_fields(cell)
        entry: dict[str, Any] = {
            "cell_type": ctype,
            "metadata": {},
            "source": _source_lines(src),
        }
        if ctype == "code":
            entry["execution_count"] = None
            entry["outputs"] = []
        nb_cells.append(entry)
    return {
        "cells": nb_cells,
        "metadata": {
            "kernelspec": {
                "display_name": "Python 3", "language": "python",
                "name": "python3",
            },
            "language_info": {"name": "python", "file_extension": ".py"},
            "runpilot": {"name": name},
        },
        "nbformat": _NBFORMAT,
        "nbformat_minor": _NBFORMAT_MINOR,
    }


def from_ipynb(nb: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse an .ipynb into RunPilot cells. Best-effort and forgiving:
    unknown cell types become markdown; source may be str or list[str]."""
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        raise ValueError("not a Jupyter notebook (missing 'cells')")
    out: list[dict[str, Any]] = []
    for i, c in enumerate(nb["cells"]):
        if not isinstance(c, dict):
            continue
        ctype = "code" if c.get("cell_type") == "code" else "markdown"
        src = c.get("source", "")
        if isinstance(src, list):
            src = "".join(str(x) for x in src)
        out.append({"id": f"c{i}", "source": str(src), "cell_type": ctype})
    return out

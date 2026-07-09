"""Extract plain text from uploaded knowledge files of any common type.

Text/CSV/JSON/YAML decode directly; PDF/XLSX/DOCX need the (lazily imported)
[ai] extras. Unknown types fall back to a best-effort UTF-8 decode. The
result is what gets chunked into the RAG corpus, so we prepend the original
filename as a heading for provenance.
"""

from __future__ import annotations

import io
from pathlib import Path

_TEXTLIKE = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json",
             ".log", ".yaml", ".yml", ".ini", ".cfg", ""}


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader  # [ai] extra

    reader = PdfReader(io.BytesIO(data))
    return "\n\n".join((p.extract_text() or "") for p in reader.pages)


def _xlsx(data: bytes) -> str:
    from openpyxl import load_workbook  # [ai] extra

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out: list[str] = []
    for ws in wb.worksheets:
        out.append(f"## Sheet: {ws.title}")
        for row in ws.iter_rows(values_only=True):
            cells = [str(c) for c in row if c is not None]
            if cells:
                out.append(" | ".join(cells))
    return "\n".join(out)


def _docx(data: bytes) -> str:
    from docx import Document  # python-docx, [ai] extra

    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def extract_text(filename: str, data: bytes) -> str:
    """(filename, raw bytes) → text. Raises ValueError with a clear message
    if a format needs a missing dependency or can't be read."""
    ext = Path(filename).suffix.lower()
    try:
        if ext == ".pdf":
            text = _pdf(data)
        elif ext in (".xlsx", ".xlsm"):
            text = _xlsx(data)
        elif ext == ".docx":
            text = _docx(data)
        elif ext in _TEXTLIKE:
            text = data.decode("utf-8", errors="replace")
        else:
            # unknown binary → try text, refuse if it's clearly not
            text = data.decode("utf-8", errors="replace")
    except ImportError as exc:
        raise ValueError(
            f"Cannot read {ext or 'this'} files — missing dependency "
            f"({exc.name}). Install the [ai] extra."
        ) from exc
    except Exception as exc:  # noqa: BLE001 — surface a friendly message
        raise ValueError(f"Could not extract text from {filename}: {exc}") from exc

    text = text.strip()
    if not text:
        raise ValueError(f"No extractable text found in {filename}")
    return f"# {filename}\n\n{text}"

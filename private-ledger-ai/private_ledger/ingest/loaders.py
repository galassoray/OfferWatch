"""Turn uploaded files into text segments that carry an exact citation locator.

A segment never spans two PDF pages or a non-contiguous row range, so every
chunk derived from it can be cited precisely ("statement.pdf p. 3",
"bank.csv rows 2-31").
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from pathlib import Path

SUPPORTED = {
    ".pdf": "pdf",
    ".csv": "csv",
    ".txt": "text",
    ".md": "text",
    ".ofx": "text",  # OFX/QFX statements are text; parsed as text in this MVP
    ".qfx": "text",
}

TEXT_ENCODINGS = ("utf-8-sig", "cp1252", "latin-1")  # cp1252: common in Windows bank exports


class LoadError(RuntimeError):
    pass


@dataclass
class Segment:
    text: str
    locator: dict
    label: str


@dataclass
class Loaded:
    kind: str
    segments: list[Segment]
    units: int  # pages / data rows / lines
    warnings: list[str] = field(default_factory=list)


def kind_for(name: str) -> str | None:
    return SUPPORTED.get(Path(name).suffix.lower())


def _decode(data: bytes) -> str:
    for enc in TEXT_ENCODINGS:
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise LoadError("could not decode text")  # pragma: no cover - latin-1 decodes anything


def load_pdf(path: Path) -> Loaded:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    with path.open("rb") as fh:
        if fh.read(5) != b"%PDF-":
            raise LoadError("file does not look like a PDF")
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            raise LoadError("PDF is password-protected; remove the password and upload again")
        pages = list(reader.pages)
    except PdfReadError as exc:
        raise LoadError(f"unreadable PDF: {exc}") from exc

    segments: list[Segment] = []
    empty: list[int] = []
    for number, page in enumerate(pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception:  # pypdf raises many types on damaged pages
            empty.append(number)
            continue
        text = "\n".join(line.rstrip() for line in text.splitlines()).strip()
        if len(text) < 20:
            empty.append(number)
            continue
        segments.append(Segment(text, {"page": number}, f"p. {number}"))
    warnings = []
    if empty:
        shown = ", ".join(map(str, empty[:15])) + ("..." if len(empty) > 15 else "")
        warnings.append(f"no extractable text on page(s) {shown} - scanned images need OCR (not in this MVP)")
    return Loaded("pdf", segments, len(pages), warnings)


def load_csv(path: Path, budget_chars: int) -> Loaded:
    """Group rows into segments under ``budget_chars``, each row rendered as 'col=value'.

    Row numbers are spreadsheet line numbers (header = row 1), so a reviewer can
    open the CSV in Excel and land on the cited rows.
    """
    text = _decode(path.read_bytes())
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    rows = [r for r in rows if any(cell.strip() for cell in r)]
    if not rows:
        raise LoadError("CSV is empty")
    header = [h.strip() or f"col{i + 1}" for i, h in enumerate(rows[0])]
    data = rows[1:]
    if not data:
        raise LoadError("CSV has a header but no data rows")

    header_line = "Columns: " + " | ".join(header)
    segments: list[Segment] = []
    buf: list[str] = []
    start = 2
    size = len(header_line)
    for offset, row in enumerate(data):
        row_no = offset + 2
        cells = [f"{header[i] if i < len(header) else f'col{i + 1}'}={v.strip()}" for i, v in enumerate(row) if v.strip()]
        line = f"Row {row_no}: " + "; ".join(cells)
        if buf and size + len(line) + 1 > budget_chars:
            segments.append(_csv_segment(header_line, buf, start, row_no - 1))
            buf, start, size = [], row_no, len(header_line)
        buf.append(line)
        size += len(line) + 1
    if buf:
        segments.append(_csv_segment(header_line, buf, start, len(data) + 1))
    return Loaded("csv", segments, len(data))


def _csv_segment(header_line: str, lines: list[str], first: int, last: int) -> Segment:
    label = f"row {first}" if first == last else f"rows {first}-{last}"
    return Segment(header_line + "\n" + "\n".join(lines), {"rows": [first, last]}, label)


def load_text(path: Path, lines_per_segment: int = 60) -> Loaded:
    lines = _decode(path.read_bytes()).splitlines()
    segments = []
    for i in range(0, len(lines), lines_per_segment):
        block = lines[i : i + lines_per_segment]
        body = "\n".join(block).strip()
        if body:
            first, last = i + 1, i + len(block)
            segments.append(Segment(body, {"lines": [first, last]}, f"lines {first}-{last}"))
    return Loaded("text", segments, len(lines))


def load(path: Path, kind: str, budget_chars: int) -> Loaded:
    if kind == "pdf":
        return load_pdf(path)
    if kind == "csv":
        return load_csv(path, budget_chars)
    if kind == "text":
        return load_text(path)
    raise LoadError(f"unsupported file type {kind!r}")

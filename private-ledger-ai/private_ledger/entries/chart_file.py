"""Read a chart-of-accounts file (CSV or Excel, first sheet) into rows for controls.chart."""

from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path

from private_ledger.controls.chart import ChartImportError, ChartRow
from private_ledger.entries.bulk_csv import _cell_text, _decode

REQUIRED = ("code", "name", "type")
ALIASES = {"account": "code", "account_code": "code", "acct": "code", "number": "code", "account_number": "code",
           "account_name": "name", "description": "name", "account_type": "type", "category": "type",
           "status": "active", "is_active": "active"}
MAX_BYTES = 2 * 1024 * 1024
TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "templates" / "chart_of_accounts_template.csv"


def _key(h) -> str:
    k = str(h if h is not None else "").strip().lower().replace(" ", "_").replace("-", "_")
    return ALIASES.get(k, k)


def read_chart_file(path: Path) -> tuple[list[ChartRow], str]:
    """Returns (rows, sha256). Raises ChartImportError for an unusable file."""
    data = path.read_bytes()
    if len(data) > MAX_BYTES:
        raise ChartImportError("The file is larger than 2 MB.")
    digest = hashlib.sha256(data).hexdigest()
    if data[:4] == b"PK\x03\x04" or path.suffix.lower() == ".xlsx":
        try:
            from openpyxl import load_workbook
            wb = load_workbook(str(path), read_only=True, data_only=True)
        except Exception as exc:
            raise ChartImportError(f"Could not open the Excel file ({type(exc).__name__}).") from None
        try:
            it = wb.worksheets[0].iter_rows(values_only=True)
            header = next(it, None)
            body = [(n, [_cell_text(v) for v in raw]) for n, raw in enumerate(it, start=2)]
        finally:
            wb.close()
        if header is None:
            raise ChartImportError("The first sheet is empty.")
    else:
        text = _decode(data)
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.reader(io.StringIO(text), dialect)
        header = next(reader, None)
        if header is None:
            raise ChartImportError("The file is empty.")
        body = list(enumerate(reader, start=2))
    cols: dict[str, int] = {}
    for i, h in enumerate(header):
        cols.setdefault(_key(h), i)
    missing = [c for c in REQUIRED if c not in cols]
    if missing:
        raise ChartImportError(f"Missing column(s): {', '.join(missing)}. Expected: code, name, type "
                               "(optional: active). Download the template.")
    rows = []
    for n, raw in body:
        cells = [str(c) for c in raw]
        if not any(c.strip() for c in cells):
            continue
        get = lambda col: cells[cols[col]].strip() if col in cols and cols[col] < len(cells) else ""  # noqa: E731
        rows.append(ChartRow(f"row {n}", get("code"), get("name"), get("type"), get("active")))
    return rows, digest

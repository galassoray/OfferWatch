"""Formatted Excel workbooks for every export: one look across the app.

An export describes *what* it contains as a ``Report`` (a header block, sheets, and on each sheet a
sequence of sections: tables, key figures and text); ``render_xlsx`` decides *how* it looks, the same
way for every export:

* **Header block** at the top of every sheet: the document title, then Client, Period, Prepared by,
  Generated at and Status (coloured by meaning), on a light band, followed by one blank row.
* **Sections** with a bold white-on-blue title bar, a bold column-header row, the data, and a bold
  total row (single rule above, double rule below) where amounts add up.
* **Real numbers and dates**: amounts in the accounting format (thousands separators, two decimals,
  negatives in parentheses, aligned), dates as Excel dates; text that looks like a formula is stored
  as text (no formula injection, no visible apostrophes).
* **Readable widths**: each column is sized to its content within sensible limits; long text wraps.
* **Frozen panes** below the column headers of the main table, gridlines off, landscape printing fitted
  to the page width with the column headers repeated on every page and "Page x of y" in the footer.
* **About this file** at the bottom of the first sheet: the technical metadata and integrity details
  (generator, audit checkpoint, automated run), kept out of the primary view.

Pure: builds bytes, reads and writes nothing else.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from private_ledger.controls.reconciliation import parse_signed_cents

AMOUNT_FORMAT = '_(* #,##0.00_);_(* (#,##0.00);_(* "-"??_);_(@_)'
DATE_FORMAT = "yyyy-mm-dd"

NAVY, INK, MUTED = "1F3B5C", "1F2937", "5B6675"
BAND, HEAD_FILL, RULE, ZEBRA = "F2F5F9", "DCE6F2", "C7D0DB", "FAFBFC"
TONES = {"good": ("E6F4EA", "13723B"), "attention": ("FDF3E1", "8A4B00"), "info": ("EAF0F8", "1F4F8F")}

STATUS_INK = {"done": "13723B", "approved": "13723B", "reconciled": "13723B", "balanced": "13723B",
              "needs attention": "8A4B00", "attention": "8A4B00", "high": "8A4B00", "rejected": "8A4B00",
              "open": "1F4F8F", "pending review": "1F4F8F"}

_thin = Side(style="thin", color=RULE)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_RISKY = ("=", "+", "-", "@", "\t", "\r")


# ------------------------------------------------------------------ the model an export fills in
@dataclass
class Col:
    title: str
    kind: str = "text"          # text | wrap | amount | date | int | status
    width: float | None = None  # characters; None = from the content


@dataclass
class Table:
    title: str
    columns: list[Col]
    rows: list[list]
    total: str | None = None    # label of a bold total row that adds up the amount columns
    empty: str = "None."
    note: str = ""
    freeze: bool = False        # the main table: panes frozen below its column headers
    filter: bool = False        # Excel filter buttons on its header row
    bold_rows: set[int] = field(default_factory=set)   # indexes of rows to show in bold (subtotals)


@dataclass
class Facts:
    """Key figures: label on the left, value under ``value_col`` (0-based), strong rows in bold."""
    title: str
    rows: list[tuple]           # (label, value, kind, strong)
    value_col: int = 2


@dataclass
class Text:
    title: str
    lines: list[str]


@dataclass
class Sheet:
    name: str
    blocks: list


@dataclass
class Report:
    title: str
    client: str
    period: str
    prepared_by: str
    generated_at: str           # 'YYYY-MM-DD HH:MM:SS UTC'
    status: str = ""
    tone: str = "info"          # good | attention | info
    header_extra: list[tuple[str, str]] = field(default_factory=list)
    sheets: list[Sheet] = field(default_factory=list)
    about: list[tuple[str, str]] = field(default_factory=list)


# ------------------------------------------------------------------ values
def cents_of(value) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return parse_signed_cents(str(value).replace(" ", ""))


def _put(cell, value, kind: str):
    """Write one value with its real type and format."""
    if kind == "amount":
        c = cents_of(value)
        if c is not None:
            cell.value = c / 100
            cell.number_format = AMOUNT_FORMAT
            cell.alignment = Alignment(vertical="top")
            return
    elif kind == "date" and isinstance(value, str) and _DATE.fullmatch(value.strip()):
        y, m, d = map(int, value.strip().split("-"))
        cell.value = date(y, m, d)
        cell.number_format = DATE_FORMAT
        cell.alignment = Alignment(horizontal="left", vertical="top")
        return
    elif kind == "int" and isinstance(value, int) and not isinstance(value, bool):
        cell.value = value
        cell.alignment = Alignment(horizontal="right", vertical="top", indent=1)
        return
    text = "" if value is None else str(value)
    cell.value = text
    if kind == "status" and text:
        ink = STATUS_INK.get(text.split(" (")[0].split(":")[0].strip().lower())
        if ink:
            cell.font = Font(bold=True, color=ink)
    if text[:1] in _RISKY and cents_of(text) is None:
        cell.data_type = "s"            # stored as text: Excel never evaluates it
        cell.quotePrefix = True
    if kind in ("amount", "int") and text:
        cell.alignment = Alignment(horizontal="right", vertical="top", indent=1 if kind == "int" else 0)


def _text_len(value, kind: str) -> int:
    if value is None or value == "":
        return 0
    if kind == "amount":
        c = cents_of(value)
        return len(f"{abs(c) / 100:,.2f}") + 3 if c is not None else len(str(value))
    if kind == "date":
        return 10
    return max(len(part) for part in str(value).split("\n"))


LIMITS = {"text": (8, 34), "wrap": (18, 46), "amount": (13, 18), "date": (11, 11), "int": (6, 12),
          "status": (10, 20)}


# ------------------------------------------------------------------ rendering
def render_xlsx(report: Report) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for n, sheet in enumerate(report.sheets):
        _sheet(wb, report, sheet, about=report.about if n == 0 else [])
    wb.properties.title = f"{report.title} - {report.client}"
    wb.properties.creator = "Private Ledger AI"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _sheet(wb, report: Report, sheet: Sheet, about: list[tuple[str, str]]):
    ws = wb.create_sheet(_sheet_name(sheet.name))
    ws.sheet_view.showGridLines = False
    tables = [b for b in sheet.blocks if isinstance(b, Table)]
    width = max([len(t.columns) for t in tables] + [b.value_col + 1 for b in sheet.blocks if isinstance(b, Facts)]
                + [4])
    widths = _widths(sheet, width)
    width = len(widths)
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    row = _header_block(ws, report, width)
    freeze_at = None
    for block in sheet.blocks:
        if isinstance(block, Table):
            row, header_row = _table(ws, block, row, width)
            if block.freeze and freeze_at is None:
                freeze_at = header_row
        elif isinstance(block, Facts):
            row = _facts(ws, block, row, width)
        elif isinstance(block, Text):
            row = _text(ws, block, row, width)
        row += 1
    if about:
        row = _about(ws, about, row, width)
    if freeze_at:
        ws.freeze_panes = ws.cell(row=freeze_at + 1, column=1)
        ws.print_title_rows = f"{freeze_at}:{freeze_at}"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins.left = ws.page_margins.right = 0.5
    ws.oddFooter.left.text = f"{report.title} - {report.client}"
    ws.oddFooter.right.text = "Page &P of &N"
    return ws


def _sheet_name(name: str) -> str:
    return re.sub(r"[\[\]:*?/\\]", " ", name)[:31] or "Sheet"


def spans(t: Table, width: int) -> bool:
    """A table's last column, when it is long text, spans the rest of the sheet (one grid per sheet)."""
    return bool(t.columns) and t.columns[-1].kind == "wrap" and len(t.columns) < width


def _need(t: Table, i: int) -> float:
    col = t.columns[i]
    lo, hi = LIMITS.get(col.kind, LIMITS["text"])
    if col.width:
        return col.width
    longest = max([_text_len(r[i], col.kind) for r in t.rows if i < len(r)] + [0])
    title_word = max(len(w) for w in col.title.split()) if col.title else 0
    return max(lo, min(hi, max(longest, title_word) + 2))


def _widths(sheet: Sheet, width: int) -> list[float]:
    """Each column as wide as its content needs, within the limits of its kind (long text wraps).

    Tables on one sheet share its columns; a table whose last column is long text lets that column span
    to the right edge, so a wide note column never pushes the other tables' columns apart."""
    best = [0.0] * width
    tables = [b for b in sheet.blocks if isinstance(b, Table)]
    for t in tables:
        for i in range(len(t.columns) - (1 if spans(t, width) else 0)):
            best[i] = max(best[i], _need(t, i))
    short = max([_need(t, len(t.columns) - 1) - sum(best[len(t.columns) - 1:]) for t in tables if spans(t, width)]
                + [0])
    if short > 0:                                 # one trailing column that only long text runs into
        best.append(max(short, 6))
    for b in sheet.blocks:
        if isinstance(b, Facts):
            longest_label = max([len(str(r[0])) for r in b.rows] + [0])
            span = sum(best[:b.value_col]) or 1
            if longest_label + 2 > span:           # labels sit in merged cells left of the value; long ones wrap
                best[b.value_col - 1] += min(longest_label + 2 - span, max(0, 50 - span))
            best[b.value_col] = max(best[b.value_col], 15)
    best[0] = max(best[0], 14)                    # header block labels ("Generated at")
    return [round(max(6, w), 1) for w in best]


def _lines(text, chars: float) -> int:
    """How many lines ``text`` takes when wrapped in a cell ``chars`` wide (Excel does not size merged cells)."""
    per = max(8.0, chars * 1.15 - 1)
    return sum(max(1, -(-len(part) // int(per))) for part in str(text or "").split("\n"))


def _fit(ws, row: int, text, chars: float, line_height: float = 15.0) -> None:
    n = _lines(text, chars)
    if n > 1:
        current = ws.row_dimensions[row].height or 0
        ws.row_dimensions[row].height = max(current, n * line_height)


def _span_width(ws, first: int, last: int) -> float:
    return sum(ws.column_dimensions[get_column_letter(c)].width or 8.43 for c in range(first, last + 1))


def _merge(ws, row: int, first: int, last: int):
    if last > first:
        ws.merge_cells(start_row=row, start_column=first, end_row=row, end_column=last)


def _header_block(ws, report: Report, width: int) -> int:
    band = PatternFill("solid", fgColor=BAND)
    title = ws.cell(row=1, column=1, value=report.title)
    title.font = Font(size=15, bold=True, color=NAVY)
    _merge(ws, 1, 1, width)
    ws.row_dimensions[1].height = 24
    rows = [("Client", report.client), ("Period", report.period or "Not limited"),
            ("Prepared by", report.prepared_by or "-"), ("Generated at", report.generated_at)]
    rows += report.header_extra
    if report.status:
        rows.append(("Status", report.status))
    r = 2
    for label, value in rows:
        lab = ws.cell(row=r, column=1, value=label)
        lab.font = Font(bold=True, color=MUTED)
        lab.alignment = Alignment(vertical="top")
        val = ws.cell(row=r, column=2)
        _put(val, value, "text")
        val.alignment = Alignment(wrap_text=True, vertical="top")
        _merge(ws, r, 2, width)
        _fit(ws, r, value, _span_width(ws, 2, width))
        for c in range(1, width + 1):
            ws.cell(row=r, column=c).fill = band
        if label == "Status":
            fill, ink = TONES.get(report.tone, TONES["info"])
            for c in range(2, width + 1):
                ws.cell(row=r, column=c).fill = PatternFill("solid", fgColor=fill)
            val.font = Font(bold=True, color=ink)
        r += 1
    for c in range(1, width + 1):
        ws.cell(row=r - 1, column=c).border = Border(bottom=Side(style="medium", color=NAVY))
    return r + 1                                   # one blank row before the first section


def _section_title(ws, title: str, row: int, width: int, fill: str = NAVY, ink: str = "FFFFFF") -> None:
    cell = ws.cell(row=row, column=1, value=title)
    cell.font = Font(bold=True, size=12, color=ink)
    for c in range(1, width + 1):
        ws.cell(row=row, column=c).fill = PatternFill("solid", fgColor=fill)
    _merge(ws, row, 1, width)
    ws.row_dimensions[row].height = 20


def _table(ws, t: Table, row: int, width: int) -> tuple[int, int]:
    _section_title(ws, t.title, row, width)
    row += 1
    header_row = row
    for i, col in enumerate(t.columns, 1):
        cell = ws.cell(row=row, column=i, value=col.title)
        cell.font = Font(bold=True, color=INK)
        cell.fill = PatternFill("solid", fgColor=HEAD_FILL)
        cell.border = Border(bottom=Side(style="thin", color=NAVY))
        right = col.kind in ("amount", "int")
        cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="right" if right else "left",
                                   indent=1 if (i > 1 and not right) or col.kind == "int" else 0)
    if spans(t, width):
        for c in range(len(t.columns) + 1, width + 1):
            ws.cell(row=row, column=c).fill = PatternFill("solid", fgColor=HEAD_FILL)
            ws.cell(row=row, column=c).border = Border(bottom=Side(style="thin", color=NAVY))
        _merge(ws, row, len(t.columns), width)
    row += 1
    if not t.rows:
        cell = ws.cell(row=row, column=1, value=t.empty)
        cell.font = Font(italic=True, color=MUTED)
        _merge(ws, row, 1, len(t.columns))
        row += 1
    span = spans(t, width)
    last = len(t.columns)
    for n, values in enumerate(t.rows):
        for i, col in enumerate(t.columns, 1):
            cell = ws.cell(row=row, column=i)
            value = values[i - 1] if i - 1 < len(values) else ""
            _put(cell, value, col.kind)
            if col.kind in ("wrap", "text", "status"):
                cell.alignment = Alignment(wrap_text=col.kind == "wrap", vertical="top", indent=1 if i > 1 else 0)
                if col.kind == "wrap":
                    _fit(ws, row, value, _span_width(ws, i, width if span and i == last else i))
            cell.border = Border(bottom=_thin)
            if n % 2:
                cell.fill = PatternFill("solid", fgColor=ZEBRA)
            if n in t.bold_rows:
                cell.font = Font(bold=True)
        if span:
            for c in range(last + 1, width + 1):
                extra = ws.cell(row=row, column=c)
                extra.border = Border(bottom=_thin)
                if n % 2:
                    extra.fill = PatternFill("solid", fgColor=ZEBRA)
            _merge(ws, row, last, width)
        row += 1
    if t.filter and t.rows:
        ws.auto_filter.ref = f"A{header_row}:{get_column_letter(len(t.columns))}{row - 1}"
    if t.total is not None and t.rows:
        amount_cols = [i for i, c in enumerate(t.columns) if c.kind == "amount"]
        label_col = next((i for i in range(len(t.columns)) if i not in amount_cols), 0)
        totals = {i: sum(cents_of(r[i]) or 0 for k, r in enumerate(t.rows) if i < len(r) and k not in t.bold_rows)
                  for i in amount_cols}            # subtotal rows are not added again into the total
        for i, col in enumerate(t.columns):
            cell = ws.cell(row=row, column=i + 1)
            if i == label_col:
                cell.value = t.total
            elif i in totals:
                cell.value = totals[i] / 100
                cell.number_format = AMOUNT_FORMAT
            cell.font = Font(bold=True)
            cell.border = Border(top=Side(style="thin", color=INK), bottom=Side(style="double", color=INK))
        row += 1
    if t.note:
        cell = ws.cell(row=row, column=1, value=t.note)
        cell.font = Font(italic=True, size=9, color=MUTED)
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        _merge(ws, row, 1, width)
        _fit(ws, row, t.note, _span_width(ws, 1, width) * 1.1, 13)
        row += 1
    return row, header_row


def _facts(ws, f: Facts, row: int, width: int) -> int:
    _section_title(ws, f.title, row, width)
    row += 1
    for label, value, kind, strong in f.rows:
        lab = ws.cell(row=row, column=1, value=label)
        lab.alignment = Alignment(wrap_text=True, vertical="top")
        _merge(ws, row, 1, f.value_col)
        val = ws.cell(row=row, column=f.value_col + 1)
        _put(val, value, kind)
        _fit(ws, row, label, _span_width(ws, 1, f.value_col))
        if kind != "amount":
            val.alignment = Alignment(wrap_text=True, vertical="top")
            _merge(ws, row, f.value_col + 1, width)
            _fit(ws, row, value, _span_width(ws, f.value_col + 1, width))
        if strong:
            lab.font = Font(bold=True)
            val.font = Font(bold=True)
            val.border = Border(top=Side(style="thin", color=INK))
        row += 1
    return row


def _text(ws, t: Text, row: int, width: int) -> int:
    _section_title(ws, t.title, row, width)
    row += 1
    for line in t.lines:
        cell = ws.cell(row=row, column=1)
        _put(cell, line, "text")
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        _merge(ws, row, 1, width)
        _fit(ws, row, line, _span_width(ws, 1, width))
        row += 1
    return row


def _about(ws, rows: list[tuple[str, str]], row: int, width: int) -> int:
    _section_title(ws, "About this file", row, width, fill="E5E9EF", ink=MUTED)
    row += 1
    for label, value in rows:
        lab = ws.cell(row=row, column=1, value=label)
        lab.font = Font(size=9, bold=True, color=MUTED)
        lab.alignment = Alignment(vertical="top")
        val = ws.cell(row=row, column=2)
        _put(val, value, "text")
        val.font = Font(size=9, color=MUTED)
        val.alignment = Alignment(wrap_text=True, vertical="top")
        _merge(ws, row, 2, width)
        _fit(ws, row, value, _span_width(ws, 2, width) * 1.1, 12.5)
        row += 1
    return row

"""Bulk upload of proposed journal entries from a CSV or Excel (.xlsx, first sheet) file.

Columns (header names are case-insensitive):
    required  date, memo, account, debit, credit
    optional  entry      rows with the same value form one entry
              line_memo  memo for that line

Without an ``entry`` column, consecutive rows with the same date and memo form
one entry. Each entry is pre-checked with the pure validator. Valid entries are
queued as pending proposals with source ``user:bulk-upload``; invalid ones are
reported by CSV row number and NOT queued. Nothing here posts: a named reviewer
approves each proposal, and the validator runs again at that moment.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

from private_ledger.controls import audit
from private_ledger.controls.validation import validate_journal_entry
from private_ledger.db import transaction
from private_ledger.entries.common import (
    clean_account,
    clean_amount,
    describe_errors,
    normalize_date,
    read_chart,
    read_lock,
    submit_user_entry,
)
from private_ledger.workspaces import Workspace

SOURCE = "user:bulk-upload"
REQUIRED = ("date", "memo", "account", "debit", "credit")
OPTIONAL = ("entry", "line_memo")
MAX_ROWS = 5000
MAX_BYTES = 5 * 1024 * 1024
TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "templates" / "journal_entry_template.csv"


XLSX_TEMPLATE_PATH = TEMPLATE_PATH.with_suffix(".xlsx")


class BulkUploadError(ValueError):
    """The whole file is unusable (missing columns, too big, already uploaded...)."""


@dataclass
class EntryOutcome:
    rows: str                     # "rows 2-3"
    date: str
    memo: str
    proposal_id: int | None = None
    errors: list[str] = field(default_factory=list)

    def problem_rows(self) -> list[tuple[str, str]]:
        """One (where, problem) pair per error: a single row when the validator can say which line
        is wrong, otherwise the entry's row range."""
        out = []
        for e in self.errors:
            m = re.match(r"(?:CSV|Sheet) row (\d+): (.*)", e)
            where, text = (f"row {m.group(1)}", m.group(2)) if m else (self.rows, re.sub(r"^entry: ", "", e))
            if text == "date: date must be YYYY-MM-DD":
                text = f"date '{self.date}' is not a valid date (use YYYY-MM-DD or M/D/YYYY)"
            elif text.startswith("date: "):
                text = text[len("date: "):]
            text = re.sub(r"^debits ([\d,.]+) != credits ([\d,.]+)$",
                          r"total debits \1 do not equal total credits \2", text)
            out.append((where, text[:1].upper() + text[1:]))
        # A bad amount also trips the one-side rule on the same row; that second message only confuses.
        amount_rows = {w for w, t in out if t.startswith(("More than 2 decimal", "Not a number", "Amounts must",
                                                          "Negative amounts", "Amount must", "Amount out of range"))}
        return [(w, t) for w, t in out
                if not (w in amount_rows and t == "Each line needs exactly one positive debit or credit")]


@dataclass
class BulkResult:
    file_name: str
    sha256: str
    queued: list[EntryOutcome] = field(default_factory=list)
    rejected: list[EntryOutcome] = field(default_factory=list)

    @property
    def summary(self) -> str:
        return (f"{self.file_name}: {len(self.queued)} entr{'y' if len(self.queued) == 1 else 'ies'} queued for "
                f"review, {len(self.rejected)} rejected (not queued).")


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise BulkUploadError("The file is not readable text. Save it from Excel as 'CSV UTF-8'.")


ALIASES = {"dr": "debit", "cr": "credit", "debit_amount": "debit", "credit_amount": "credit",
           "account_code": "account", "acct": "account", "entry_no": "entry", "entry_number": "entry",
           "je": "entry", "description": "memo", "line_description": "line_memo"}


def _header_key(h) -> str:
    key = str(h if h is not None else "").strip().lower().replace(" ", "_").replace("-", "_")
    return ALIASES.get(key, key)


def _tabulate(header: list, body) -> tuple[dict[str, int], list[tuple[int, dict[str, str]]]]:
    """Shared by CSV and Excel: map columns, drop blank rows, keep spreadsheet row numbers."""
    columns: dict[str, int] = {}
    for i, h in enumerate(header):
        columns.setdefault(_header_key(h), i)
    missing = [c for c in REQUIRED if c not in columns]
    if missing:
        raise BulkUploadError(f"Missing column(s): {', '.join(missing)}. Expected: "
                              f"{', '.join(REQUIRED)} (optional: {', '.join(OPTIONAL)}). "
                              "Download the example template.")
    rows = []
    for row_no, raw in body:
        if not any(str(cell).strip() for cell in raw):
            continue
        rows.append((row_no, {c: (str(raw[i]).strip() if i < len(raw) else "") for c, i in columns.items()}))
        if len(rows) > MAX_ROWS:
            raise BulkUploadError(f"More than {MAX_ROWS} rows; split the file.")
    if not rows:
        raise BulkUploadError("The file has a header but no rows.")
    return columns, rows


def _read_csv(data: bytes):
    text = _decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    try:
        header = next(reader)
    except StopIteration:
        raise BulkUploadError("The file is empty.") from None
    return _tabulate(header, ((n, raw) for n, raw in enumerate(reader, start=2)))


def _cell_text(value) -> str:
    """Excel cell -> text. Dates become YYYY-MM-DD; numbers keep their shortest exact form
    (45.1 -> "45.1"; a formula result like 3.3333333333333335 stays as is and is then
    rejected by the validator for having more than 2 decimals)."""
    from datetime import date, datetime

    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    return str(value)


def _read_xlsx(path: Path):
    try:
        from openpyxl import load_workbook
    except ImportError:  # pragma: no cover - it is in requirements.txt
        raise BulkUploadError("Excel support needs the openpyxl package (pip install -r requirements.txt).") from None
    try:
        wb = load_workbook(str(path), read_only=True, data_only=True)
    except Exception as exc:
        raise BulkUploadError(f"Could not open the Excel file ({type(exc).__name__}). Save it as .xlsx or CSV.") from None
    try:
        sheet = wb.worksheets[0]
        it = sheet.iter_rows(values_only=True)
        header = next(it, None)
        if header is None:
            raise BulkUploadError("The first sheet is empty.")
        body = [(n, [_cell_text(v) for v in raw]) for n, raw in enumerate(it, start=2)]
        if len(body) > MAX_ROWS * 2:
            raise BulkUploadError(f"More than {MAX_ROWS} rows; split the file.")
    finally:
        wb.close()  # release the file handle (Windows cannot delete an open file)
    return _tabulate(list(header), body)


def _group(columns: dict, rows: list[tuple[int, dict]]) -> list[list[tuple[int, dict]]]:
    groups: list[list[tuple[int, dict]]] = []
    if "entry" in columns:
        by_key: dict[str, list] = {}
        for row_no, r in rows:
            key = r["entry"] or f"__row{row_no}"
            if key not in by_key:
                by_key[key] = []
                groups.append(by_key[key])
            by_key[key].append((row_no, r))
        return groups
    for row_no, r in rows:
        if groups and (groups[-1][-1][1]["date"], groups[-1][-1][1]["memo"]) == (r["date"], r["memo"]):
            groups[-1].append((row_no, r))
        else:
            groups.append([(row_no, r)])
    return groups


def _rows_label(group) -> str:
    first, last = group[0][0], group[-1][0]
    return f"row {first}" if first == last else f"rows {first}-{last}"


def process_bulk_csv(ws: Workspace, path: Path, file_name: str, actor: str) -> BulkResult:
    data = path.read_bytes()
    if len(data) > MAX_BYTES:
        raise BulkUploadError(f"The file is larger than {MAX_BYTES // (1024 * 1024)} MB; split it.")
    digest = hashlib.sha256(data).hexdigest()
    name = Path(str(file_name).replace("\\", "/")).name[:200] or "upload.csv"

    conn = ws.connect()
    try:
        earlier = conn.execute(
            "SELECT ts FROM audit_log WHERE action = 'bulk_upload.processed' AND details LIKE ?",
            (f'%"sha256":"{digest}"%',)).fetchone()
    finally:
        conn.close()
    if earlier:
        raise BulkUploadError(f"This exact file was already uploaded on {earlier['ts'][:19].replace('T', ' ')} UTC. "
                              "Nothing was queued again.")

    is_xlsx = data[:4] == b"PK\x03\x04" or name.lower().endswith(".xlsx")
    columns, rows = _read_xlsx(path) if is_xlsx else _read_csv(data)
    where = "Sheet row" if is_xlsx else "CSV row"
    chart, lock = read_chart(ws), read_lock(ws)
    result = BulkResult(name, digest)

    for group in _group(columns, rows):
        label = _rows_label(group)
        first = group[0][1]
        outcome = EntryOutcome(label, first["date"], first["memo"])
        if len({(r["date"], r["memo"]) for _, r in group}) > 1:
            outcome.errors.append("rows of this entry have different dates or memos")
            result.rejected.append(outcome)
            continue
        lines = []
        for _, r in group:
            line = {"account": clean_account(r["account"])}
            if r["debit"]:
                line["debit"] = clean_amount(r["debit"])
            if r["credit"]:
                line["credit"] = clean_amount(r["credit"])
            if r.get("line_memo"):
                line["memo"] = r["line_memo"]
            lines.append(line)
        payload = {"date": normalize_date(first["date"]), "memo": first["memo"], "lines": lines}

        check = validate_journal_entry(payload, chart, lock)  # pre-check: invalid entries are not queued
        if not check.ok:
            names = {i: f"{where} {row_no}" for i, (row_no, _) in enumerate(group, start=1)}
            outcome.errors = describe_errors(check.errors, names)
            result.rejected.append(outcome)
            continue
        submitted = submit_user_entry(ws, SOURCE, payload,
                                      f"Bulk upload '{name}' ({label}, sha256 {digest[:12]}) by {actor}")
        if submitted.queued:
            outcome.proposal_id = submitted.proposal_id
            result.queued.append(outcome)
        else:  # chart changed between the two checks
            outcome.errors = describe_errors(submitted.errors)
            result.rejected.append(outcome)

    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "bulk_upload.processed", f"file:{name}", {
                "sha256": digest,
                "rows": len(rows),
                "queued_proposal_ids": [o.proposal_id for o in result.queued],
                "rejected": [{"rows": o.rows, "errors": o.errors[:5]} for o in result.rejected[:200]],
            })
    finally:
        conn.close()
    return result

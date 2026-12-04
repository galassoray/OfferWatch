"""Bulk upload of proposed journal entries from a CSV file.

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
    submit_user_entry,
)
from private_ledger.workspaces import Workspace

SOURCE = "user:bulk-upload"
REQUIRED = ("date", "memo", "account", "debit", "credit")
OPTIONAL = ("entry", "line_memo")
MAX_ROWS = 5000
MAX_BYTES = 5 * 1024 * 1024
TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "templates" / "journal_entry_template.csv"


class BulkUploadError(ValueError):
    """The whole file is unusable (missing columns, too big, already uploaded...)."""


@dataclass
class EntryOutcome:
    rows: str                     # "rows 2-3"
    date: str
    memo: str
    proposal_id: int | None = None
    errors: list[str] = field(default_factory=list)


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


def _read_rows(text: str) -> tuple[dict[str, str], list[tuple[int, dict[str, str]]]]:
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    try:
        header = next(reader)
    except StopIteration:
        raise BulkUploadError("The file is empty.") from None
    columns = {h.strip().lower().replace(" ", "_"): i for i, h in enumerate(header)}
    missing = [c for c in REQUIRED if c not in columns]
    if missing:
        raise BulkUploadError(f"Missing column(s): {', '.join(missing)}. Expected: "
                              f"{', '.join(REQUIRED)} (optional: {', '.join(OPTIONAL)}). "
                              "Download the example template.")
    rows = []
    for row_no, raw in enumerate(reader, start=2):
        if not any(cell.strip() for cell in raw):
            continue
        rows.append((row_no, {c: (raw[i].strip() if i < len(raw) else "") for c, i in columns.items()}))
        if len(rows) > MAX_ROWS:
            raise BulkUploadError(f"More than {MAX_ROWS} rows; split the file.")
    if not rows:
        raise BulkUploadError("The file has a header but no rows.")
    return columns, rows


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

    columns, rows = _read_rows(_decode(data))
    chart = read_chart(ws)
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

        check = validate_journal_entry(payload, chart)  # pre-check: invalid entries are not queued
        if not check.ok:
            names = {i: f"CSV row {row_no}" for i, (row_no, _) in enumerate(group, start=1)}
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

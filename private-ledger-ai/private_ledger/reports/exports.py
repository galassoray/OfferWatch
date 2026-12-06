"""Shared rules for every file the app exports (CSV and PDF).

* **Excel-friendly CSV**: UTF-8 with a byte-order mark (Excel then reads accents correctly),
  CRLF line ends, every field quoted when needed by the ``csv`` module, amounts written as plain
  numbers (``1234.56``) so Excel treats them as numbers.
* **No formula injection**: any text cell starting with ``= + - @``, a tab or a carriage return is
  prefixed with an apostrophe, unless it is a plain number such as ``-25.00`` (OWASP guidance).
* **Audited**: every export is saved in the client's ``reports`` folder first (the evidence copy),
  its SHA-256 is computed from the saved bytes and recorded in the audit trail with who exported it
  and what it contains; the user downloads a copy of that same file.
* **Checkpointed**: after the export event, the client's audit-chain head is copied into the
  client-list database (``controls.checkpoints``), and reports print the checkpoint they were made
  at, so a later rewrite of the whole chain is detectable.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

from private_ledger.controls import audit, checkpoints
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace, anchor_checkpoint, registry_path_for

_NUMBER = re.compile(r"-?[\d,]+(\.\d+)?")
_RISKY = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value) -> str:
    """Text that a spreadsheet will show, never evaluate."""
    text = "" if value is None else str(value)
    if text[:1] in _RISKY and not _NUMBER.fullmatch(text):
        return "'" + text
    return text


def plain_amount(cents: int | None, blank_zero: bool = False) -> str:
    """Amount as a plain number for spreadsheets: 1234.56 / -25.00 (no thousands separator)."""
    if cents is None or (blank_zero and not cents):
        return ""
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}"


def csv_text(rows) -> str:
    """Rows -> CSV text with Excel's conventions (CRLF, minimal quoting). Callers pass safe cells."""
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    return buf.getvalue()


def stamp(ts: str | None = None) -> str:
    return (ts or audit.utc_now())[:19].replace(":", "").replace("-", "").replace("T", "-")


def file_stem(text: str, limit: int = 40) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text or "")[:limit] or "export"


def current_checkpoint(ws: Workspace) -> str:
    """'event #N, hash ...' of the client's audit chain right now (printed on reports)."""
    conn = ws.connect()
    try:
        return checkpoints.label(checkpoints.head(conn))
    finally:
        conn.close()


@dataclass(frozen=True)
class SavedExport:
    download: Path        # copy offered to the user
    saved: Path           # evidence copy in the client's folder
    sha256: str
    audit_seq: int


def save_audited(ws: Workspace, name: str, data: bytes | str, *, actor: str, action: str, details: dict,
                 download_dir: Path) -> SavedExport:
    """Save ``data`` as ``reports/<name>`` in the client's folder, record ``action`` with the file's
    SHA-256 in the audit trail, and return a download copy. Text is written as UTF-8 with a BOM."""
    reports = ws.root / "reports"
    reports.mkdir(exist_ok=True)
    saved = reports / Path(name).name
    if isinstance(data, str):
        saved.write_bytes(data.encode("utf-8-sig"))
    else:
        saved.write_bytes(data)
    digest = hashlib.sha256(saved.read_bytes()).hexdigest()
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, action, f"report:{saved.name}",
                         {"sha256": digest, "bytes": saved.stat().st_size, **details})
        seq = int(conn.execute("SELECT MAX(seq) FROM audit_log").fetchone()[0])
    finally:
        conn.close()
    anchor_checkpoint(registry_path_for(ws), ws, actor, f"{action} {saved.name}")
    target = download_dir / uuid.uuid4().hex
    target.mkdir(parents=True, exist_ok=True)
    return SavedExport(Path(shutil.copy2(saved, target / saved.name)), saved, digest, seq)

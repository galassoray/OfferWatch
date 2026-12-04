"""Posted-journal export (CSV). Read-only: it formats posted entries it is given.

One flat table, one row per journal line, ready for Excel pivots or import into
other accounting software. The file is saved in the client's folder and its
SHA-256 is recorded in the audit trail as ``ledger.exported``.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import shutil
import uuid
from pathlib import Path

from private_ledger.controls import audit
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace

COLUMNS = ["Entry #", "Date", "Memo", "Line", "Account", "Account name", "Debit", "Credit", "Line memo",
           "Approved by", "Approved at (UTC)", "Proposal #", "Proposed by"]


def _safe(text) -> str:
    """Neutralise spreadsheet formulas in exported text (CSV injection)."""
    text = "" if text is None else str(text)
    return "'" + text if text[:1] in ("=", "+", "-", "@") and not re.fullmatch(r"-?[\d,]+(\.\d+)?", text) else text


def _amount(cents: int) -> str:
    return f"{cents / 100:.2f}" if cents else ""


def render_journal_csv(entries: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(COLUMNS)
    for e in entries:
        for ln in e["lines"]:
            w.writerow([e["entry_id"], e["date"], _safe(e["memo"]), ln["line_no"], ln["account"], _safe(ln["name"]),
                        _amount(ln["debit_cents"]), _amount(ln["credit_cents"]), _safe(ln["memo"]),
                        _safe(e["approved_by"]), (e["approved_at"] or "")[:19].replace("T", " "), e["proposal_id"],
                        _safe(e["proposed_by"])])
    return buf.getvalue()


def export_journal(ws: Workspace, entries: list[dict], actor: str, download_dir: Path) -> tuple[Path, int]:
    """Save the export in the client's folder, audit it, and return (download copy, audit event number)."""
    text = render_journal_csv(entries)
    name = f"posted_journal_{audit.utc_now()[:19].replace(':', '').replace('-', '').replace('T', '-')}.csv"
    reports = ws.root / "reports"
    reports.mkdir(exist_ok=True)
    saved = reports / name
    saved.write_text(text, encoding="utf-8-sig", newline="")   # BOM: Excel opens it as UTF-8
    digest = hashlib.sha256(saved.read_bytes()).hexdigest()
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "ledger.exported", f"report:{name}", {
                "sha256": digest, "entries": len(entries), "lines": sum(len(e["lines"]) for e in entries),
                "debit_cents": sum(e["debit_cents"] for e in entries),
                "credit_cents": sum(e["credit_cents"] for e in entries)})
        seq = conn.execute("SELECT MAX(seq) FROM audit_log").fetchone()[0]
    finally:
        conn.close()
    target = download_dir / uuid.uuid4().hex
    target.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy2(saved, target / name)), seq

"""Posted-journal export (CSV). Read-only: it formats posted entries it is given.

One flat table, one row per journal line, ready for Excel pivots or import into
other accounting software. The file is saved in the client's folder and its
SHA-256 is recorded in the audit trail as ``ledger.exported``.
"""

from __future__ import annotations

from pathlib import Path

from private_ledger.controls import audit
from private_ledger.reports.exports import (csv_text, current_checkpoint, plain_amount, provenance_rows, safe_cell,
                                           save_audited, stamp)
from private_ledger.workspaces import Workspace

COLUMNS = ["Entry #", "Date", "Memo", "Line", "Account", "Account name", "Debit", "Credit", "Line memo",
           "Approved by", "Approved at (UTC)", "Proposal #", "Proposed by"]
_safe = safe_cell   # kept for callers of the earlier name


def render_journal_csv(entries: list[dict], client_name: str | None = None, generated_at: str = "",
                       checkpoint: str = "") -> str:
    """The posted journal as one table. With ``client_name`` (every saved export), the standard
    identification block comes first, then a blank row, then the table."""
    dates = sorted(e["date"] for e in entries if e.get("date"))
    period = f"{dates[0]} to {dates[-1]} (every posted entry)" if dates else "no posted entries"
    rows = (provenance_rows("Posted journal", client_name, generated_at, checkpoint, period) + [[]]
            if client_name is not None else []) + [COLUMNS]
    for e in entries:
        for ln in e["lines"]:
            rows.append([e["entry_id"], e["date"], safe_cell(e["memo"]), ln["line_no"], safe_cell(ln["account"]),
                         safe_cell(ln["name"]), plain_amount(ln["debit_cents"], blank_zero=True),
                         plain_amount(ln["credit_cents"], blank_zero=True), safe_cell(ln["memo"]),
                         safe_cell(e["approved_by"]), (e["approved_at"] or "")[:19].replace("T", " "),
                         e["proposal_id"], safe_cell(e["proposed_by"])])
    return csv_text(rows)


def export_journal(ws: Workspace, entries: list[dict], actor: str, download_dir: Path) -> tuple[Path, int]:
    """Save the export in the client's folder, audit it, and return (download copy, audit event number)."""
    now = audit.utc_now()
    text = render_journal_csv(entries, ws.name, now, current_checkpoint(ws))
    out = save_audited(ws, f"posted_journal_{stamp(now)}.csv", text, actor=actor,
                       action="ledger.exported", download_dir=download_dir, details={
                           "entries": len(entries), "lines": sum(len(e["lines"]) for e in entries),
                           "debit_cents": sum(e["debit_cents"] for e in entries),
                           "credit_cents": sum(e["credit_cents"] for e in entries)})
    return out.download, out.audit_seq

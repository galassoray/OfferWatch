"""Posted-journal export (Excel workbook; CSV renderer). Read-only: it formats posted entries it is given.

One table, one row per journal line (filter buttons, frozen headers, bold totals), ready for
Excel pivots. The file is saved in the client's folder and its SHA-256 is recorded in the audit
trail as ``ledger.exported``.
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


# ------------------------------------------------------------------ Excel (the formatted export)
def build_workbook(entries: list[dict], client_name: str, prepared_by: str, generated_at: str,
                   checkpoint: str = ""):
    """The posted journal: one row per line (filterable, ready for pivots), totals in bold."""
    from private_ledger.reports.exports import about_rows, actor_label, utc_label
    from private_ledger.reports.workbook import Col, Report, Sheet, Table
    dates = sorted(e["date"] for e in entries if e.get("date"))
    rows = []
    for e in entries:
        approved = ", ".join(x for x in [e.get("approved_by") or "",
                                         (e.get("approved_at") or "")[:16].replace("T", " ")] if x)
        for ln in e["lines"]:
            rows.append([e["entry_id"], e["date"], e["memo"], ln["line_no"], ln["account"], ln["name"],
                         ln["debit_cents"] or None, ln["credit_cents"] or None, ln["memo"], approved,
                         e["proposal_id"], actor_label(e["proposed_by"])])
    debit, credit = sum(e["debit_cents"] for e in entries), sum(e["credit_cents"] for e in entries)
    table = Table("Posted journal entries", [
        Col("Entry #", "int", 8), Col("Date", "date"), Col("Memo", "wrap", 28), Col("Line", "int", 6),
        Col("Account", "text", 9), Col("Account name", "wrap", 20), Col("Debit", "amount"), Col("Credit", "amount"),
        Col("Line memo", "wrap", 22), Col("Approved (by, at UTC)", "wrap", 18), Col("Review item #", "int", 9),
        Col("Proposed by", "wrap", 13)], rows, total="Total", empty="No posted entries.", freeze=True, filter=True)
    lines = len(rows)
    status = (f"{len(entries)} posted entr{'y' if len(entries) == 1 else 'ies'}, {lines} line{'s' * (lines != 1)}; "
              + ("debits equal credits" if debit == credit else "debits and credits do not agree"))
    return Report("Posted journal", client_name,
                  f"{dates[0]} to {dates[-1]} (every posted entry)" if dates else "No posted entries",
                  prepared_by, utc_label(generated_at), status, "good" if debit == credit else "attention",
                  sheets=[Sheet("Posted journal", [table])], about=about_rows(checkpoint))


def export_workbook(ws: Workspace, entries: list[dict], actor: str, download_dir: Path):
    """Save the Excel journal in the client's folder, audit it, and return (download copy, audit event number)."""
    from private_ledger.reports.exports import save_workbook
    now = audit.utc_now()
    out = save_workbook(ws, f"posted_journal_{stamp(now)}", build_workbook(entries, ws.name, actor, now,
                                                                           current_checkpoint(ws)),
                        actor=actor, action="ledger.exported", download_dir=download_dir, details={
                            "entries": len(entries), "lines": sum(len(e["lines"]) for e in entries),
                            "debit_cents": sum(e["debit_cents"] for e in entries),
                            "credit_cents": sum(e["credit_cents"] for e in entries)})
    return out.download, out.audit_seq

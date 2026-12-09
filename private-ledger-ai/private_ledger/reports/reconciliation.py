"""Reconciliation report exports (Excel workbook; CSV renderer). Read-only: they format a finished run.

``export_workbook`` saves the formatted Excel workpaper the app offers. ``render_csv`` is one plain
table whose ``section`` column says what each row is: report details, a match, a statement exception,
an outstanding ledger item, or a statement line matched earlier / awaiting review.
"""

from __future__ import annotations

import csv
import io
from decimal import Decimal, InvalidOperation
from pathlib import Path

from private_ledger.agents.reconciliation_matcher import ReconResult
from private_ledger.controls.reconciliation import parse_signed_cents, proposal_statuses
from private_ledger.reports.exports import (GENERATOR, INTEGRITY, XLSX, SavedExport, about_rows, current_checkpoint,
                                           file_stem, provenance_rows, safe_cell, save_audited, save_workbook, stamp,
                                           utc_label)
from private_ledger.workspaces import Workspace

COLUMNS = ["Section", "Date", "Description", "Amount", "Status / reason", "Reference"]
SECTIONS = {
    "details": "Reconciliation summary",
    "match": "Proposed match",
    "exception": "Statement exception",
    "outstanding": "Outstanding ledger item",
    "earlier": "Matched earlier / awaiting review",
}


_safe = safe_cell   # formula-injection guard shared by every export


def _total(amounts) -> str:
    total = Decimal(0)
    for a in amounts:
        try:
            total += Decimal(str(a).replace(",", ""))
        except InvalidOperation:
            continue
    return f"{total:,.2f}"


def reconciliation_summary(result: ReconResult) -> dict:
    """The standard bank reconciliation, from a finished run (pure; no I/O).

    adjusted bank = statement closing balance + outstanding ledger items (in the books, not yet on the statement)
    adjusted book = book balance + statement exceptions (on the statement, not yet in the books)
    unexplained difference = adjusted bank - adjusted book   (0.00 = reconciled)
    Statement lines that could not be verified against the document are excluded and counted separately.
    """
    def cents(text):
        value = parse_signed_cents(str(text or "").replace(" ", ""))
        return value or 0

    verified = [e for e in result.exceptions if not str(e.get("reason", "")).startswith("not verifiable")]
    out_total = sum(cents(o["amount"]) for o in result.outstanding)
    exc_total = sum(cents(e.get("amount")) for e in verified)
    s = {
        "statement_opening": result.statement_opening_cents, "statement_closing": result.statement_closing_cents,
        "book": result.book_balance_cents, "outstanding_total": out_total, "exceptions_total": exc_total,
        "unverified": len(result.exceptions) - len(verified),
        "matches": len({p["proposal_id"] for p in result.proposals}),
        "split_matches": len({p["proposal_id"] for p in result.proposals if p.get("split")}),
        "undone": getattr(result, "undone", 0),
        "exceptions": len(result.exceptions), "outstanding": len(result.outstanding), "earlier": len(result.already),
        "adjusted_bank": None, "adjusted_book": None, "difference": None,
    }
    if result.book_balance_cents is not None:
        s["adjusted_book"] = result.book_balance_cents + exc_total
    if result.statement_closing_cents is not None and s["adjusted_book"] is not None:
        s["adjusted_bank"] = result.statement_closing_cents + out_total
        s["difference"] = s["adjusted_bank"] - s["adjusted_book"]
    s["status"] = ("no_statement_balance" if s["difference"] is None else
                   "reconciled" if s["difference"] == 0 else "difference")
    return s


def _m(cents):
    return "" if cents is None else f"{cents / 100:,.2f}"


def render_csv(result: ReconResult, client_name: str, statuses: dict[int, str], prepared_by: str = "",
               account_name: str = "", checkpoint: str = "", generated_at: str = "") -> str:
    """A workpaper-ready table: a details block, one section per result type, and a total row per section."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    dates = sorted({x.get("date") for x in [*result.proposals, *result.exceptions, *result.already] if x.get("date")})
    start, end = result.period_start or (dates[0] if dates else ""), result.period_end or (dates[-1] if dates else "")
    # The standard identification block (as on every export), a blank row, then the workpaper table.
    for row in provenance_rows(f"Bank reconciliation workpaper: account {result.account} {account_name}".strip(),
                               client_name, generated_at, checkpoint, f"{start} to {end}" if start else ""):
        w.writerow(row)
    w.writerow([])
    w.writerow(COLUMNS)
    sm = reconciliation_summary(result)
    status = {"reconciled": "Reconciled: no unexplained difference",
              "difference": "NOT reconciled: investigate the unexplained difference before sign-off",
              "no_statement_balance": "Statement balance not available: compare with the printed statement"}[sm["status"]]
    details = [
        ("Report", "Bank reconciliation (prepared by Private Ledger AI; matches are proposals until approved)"),
        ("Client", client_name),
        ("Statement", result.document_name),
        ("Statement period", f"{start} to {end}" if start else ""),
        ("Cash account", f"{result.account} {account_name}".strip()),
        ("Statement opening balance", _m(sm["statement_opening"])),
        ("Statement closing balance", _m(sm["statement_closing"])),
        ("Add (deduct): outstanding ledger items (in the books, not on the statement)", _m(sm["outstanding_total"])),
        ("Adjusted bank balance", _m(sm["adjusted_bank"])),
        ("Book balance at period end", _m(sm["book"])),
        ("Add (deduct): statement items not yet in the books (exceptions)", _m(sm["exceptions_total"])),
        ("Adjusted book balance", _m(sm["adjusted_book"])),
        ("Unexplained difference", _m(sm["difference"])),
        ("Status", status),
        ("Counts", f"{sm['matches']} proposed matches"
                   + (f" ({sm['split_matches']} split: one statement line to several ledger lines or the reverse)"
                      if sm["split_matches"] else "")
                   + f"; {sm['exceptions']} statement exceptions"
                   + (f" ({sm['unverified']} unverifiable, excluded from totals)" if sm["unverified"] else "")
                   + f"; {sm['outstanding']} outstanding ledger items; {sm['earlier']} matched earlier"),
        ("Undone matches", f"{sm['undone']} earlier match(es) on this statement were undone through the review "
                           "queue; the history is kept and those lines were matched afresh" if sm["undone"] else
                           "none"),
        ("Completeness", result.completeness),
        ("Prepared by", prepared_by),
        ("Matching run at (UTC)", utc_label(result.run_at)),
        ("Generated at (UTC)", utc_label(generated_at)),
        ("Generated by", GENERATOR),
        ("Audit checkpoint", checkpoint or "not available"),
        ("Integrity", INTEGRITY),
    ]
    for key, value in details:
        w.writerow([SECTIONS["details"], "", key, "", _safe(value), ""])

    def block(name, rows, amounts):
        for r in rows:
            w.writerow(r)
        if rows:
            w.writerow([name, "", f"Total ({len(rows)})", _total(amounts), "", ""])

    def match_row(p):
        status = statuses.get(p["proposal_id"], "pending")
        if p.get("split"):
            entries = ", ".join(f"#{e}" for e in p.get("journal_entry_ids") or [p["journal_entry_id"]])
            return [SECTIONS["match"], p["date"], _safe(p["description"]), p["amount"],
                    f"split match proposal {status} ({p['split']})",
                    f"proposal #{p['proposal_id']}; journal entries {entries}"]
        return [SECTIONS["match"], p["date"], _safe(p["description"]), p["amount"], f"match proposal {status}",
                f"proposal #{p['proposal_id']}; journal entry #{p['journal_entry_id']}"]

    block(SECTIONS["match"], [match_row(p) for p in result.proposals], [p["amount"] for p in result.proposals])
    block(SECTIONS["exception"], [
        [SECTIONS["exception"], e.get("date", ""), _safe(e.get("description", "")), e.get("amount", ""),
         _safe(e.get("explanation") or e.get("reason", "")),
         _safe(f"{e.get('document', '')} {e.get('locator', '')}".strip())]
        for e in result.exceptions], [e.get("amount", "") for e in result.exceptions])
    block(SECTIONS["outstanding"], [
        [SECTIONS["outstanding"], o["date"], _safe(o["memo"]), o["amount"], "in the ledger, not on this statement",
         f"journal entry #{o['journal_entry_id']}"] for o in result.outstanding],
        [o["amount"] for o in result.outstanding])
    block(SECTIONS["earlier"], [
        [SECTIONS["earlier"], a.get("date", ""), _safe(a.get("description", "")), a.get("amount", ""),
         a.get("status", ""), f"proposal #{a['proposal_id']}" if a.get("proposal_id") else ""]
        for a in result.already], [a.get("amount", "") for a in result.already])
    return buf.getvalue()


def _accounts(ws: Workspace):
    conn = ws.connect()
    try:
        return conn.execute("SELECT code, name FROM accounts").fetchall()
    finally:
        conn.close()


def _context(ws: Workspace, result: ReconResult):
    conn = ws.connect()
    try:
        statuses = proposal_statuses(conn, sorted({p["proposal_id"] for p in result.proposals}))
    finally:
        conn.close()
    chart = {r["code"]: r["name"] for r in _accounts(ws)}
    return statuses, chart.get(result.account, "")


def _name(result: ReconResult, ext: str) -> str:
    stem = file_stem(Path(result.document_name or "statement").stem)
    return f"reconciliation_{stem}_{stamp(result.run_at)}.{ext}"


def _details(result: ReconResult, fmt: str) -> dict:
    sm = reconciliation_summary(result)
    return {"format": fmt, "matches": sm["matches"], "split_matches": sm["split_matches"],
            "exceptions": len(result.exceptions), "outstanding": len(result.outstanding), "run_at": result.run_at,
            "status": sm["status"], "difference_cents": sm["difference"]}


def export_report(ws: Workspace, result: ReconResult, actor: str, download_dir: Path) -> Path:
    """Save the CSV workpaper in the client's folder (evidence copy, audited) and return a copy for download."""
    statuses, account_name = _context(ws, result)
    text = render_csv(result, ws.name, statuses, actor, account_name, current_checkpoint(ws))
    return save_audited(ws, _name(result, "csv"), text, actor=actor, action="reconciliation.report_saved",
                        details=_details(result, "csv"), download_dir=download_dir).download


def export_pdf(ws: Workspace, result: ReconResult, actor: str, download_dir: Path) -> SavedExport:
    """Save the PDF workpaper (1-2 pages) in the client's folder, audited, and return the saved export."""
    from private_ledger.reports.recon_pdf import render_pdf   # local: fpdf2 is only needed for PDF export

    statuses, account_name = _context(ws, result)
    data = render_pdf(result, ws.name, statuses, actor, account_name, current_checkpoint(ws))
    return save_audited(ws, _name(result, "pdf"), data, actor=actor, action="reconciliation.report_saved",
                        details=_details(result, "pdf"), download_dir=download_dir)


# ------------------------------------------------------------------ Excel workpaper (the formatted export)
STATUS_WORDS = {"approved": "Approved", "pending": "Pending review", "rejected": "Rejected"}


def build_workbook(result: ReconResult, client_name: str, statuses: dict[int, str], prepared_by: str = "",
                   account_name: str = "", checkpoint: str = "", generated_at: str = ""):
    """The reconciliation workpaper as a formatted Excel report (same figures as the CSV and PDF)."""
    from private_ledger.reports.workbook import Col, Facts, Report, Sheet, Table, Text
    sm = reconciliation_summary(result)
    dates = sorted({x.get("date") for x in [*result.proposals, *result.exceptions, *result.already] if x.get("date")})
    start, end = result.period_start or (dates[0] if dates else ""), result.period_end or (dates[-1] if dates else "")
    status, tone = {"reconciled": ("Reconciled: adjusted bank and book balances agree", "good"),
                    "difference": (f"Not reconciled: unexplained difference of {_m(sm['difference'])}; investigate "
                                   "before sign-off", "attention"),
                    "no_statement_balance": ("Statement balance not available: compare the adjusted book balance with "
                                             "the printed statement", "info")}[sm["status"]]

    def amt(c):
        return c if c is not None else "not available"

    summary = [("Statement closing balance", amt(sm["statement_closing"]), "amount", False),
               ("Add (deduct): outstanding items (in the books, not yet on the statement)", sm["outstanding_total"],
                "amount", False),
               ("Adjusted bank balance", amt(sm["adjusted_bank"]), "amount", True),
               ("Book balance at period end", amt(sm["book"]), "amount", False),
               ("Add (deduct): statement items not yet in the books", sm["exceptions_total"], "amount", False),
               ("Adjusted book balance", amt(sm["adjusted_book"]), "amount", True),
               ("Unexplained difference", amt(sm["difference"]), "amount", True)]
    if sm["statement_opening"] is not None:
        summary.insert(0, ("Statement opening balance", sm["statement_opening"], "amount", False))

    def match_row(p):
        word = STATUS_WORDS.get(statuses.get(p["proposal_id"], "pending"), "Pending review")
        if p.get("split"):
            entries = ", ".join(str(e) for e in p.get("journal_entry_ids") or [p["journal_entry_id"]])
            return [p["date"], p["description"], p["amount"], f"{word} (split match)", p["proposal_id"], entries]
        return [p["date"], p["description"], p["amount"], word, p["proposal_id"], p["journal_entry_id"]]

    date_c, amount_c = Col("Date", "date"), Col("Amount", "amount")
    sheets = [Sheet("Reconciliation", [
        Facts("Reconciliation summary", summary, value_col=2),
        Table("Proposed matches", [date_c, Col("Statement description", "wrap", 34), amount_c,
                                   Col("Review status", "text", 22), Col("Review item #", "int", 10),
                                   Col("Journal entry #", "int", 12)],
              [match_row(p) for p in result.proposals], total="Total proposed matches",
              empty="No new matches were proposed."),
        Table("Statement exceptions (on the statement, not in the books)",
              [date_c, Col("Description", "wrap", 34), amount_c, Col("What it means", "wrap", 44),
               Col("Where in the statement", "text", 24)],
              [[e.get("date", ""), e.get("description", ""), e.get("amount", ""),
                e.get("explanation") or e.get("reason", ""),
                f"{e.get('document', '')}, {e.get('locator', '')}".strip(", ")] for e in result.exceptions],
              total="Total statement exceptions", empty="None: every statement line is matched or under review."),
        Table("Outstanding items (in the books, not on the statement)",
              [date_c, Col("Memo", "wrap", 34), amount_c, Col("Journal entry #", "int", 12)],
              [[o["date"], o["memo"], o["amount"], o["journal_entry_id"]] for o in result.outstanding],
              total="Total outstanding items", empty="None."),
        Table("Matched earlier or awaiting review",
              [date_c, Col("Description", "wrap", 34), amount_c, Col("Status", "text", 22),
               Col("Review item #", "int", 10)],
              [[a.get("date", ""), a.get("description", ""), a.get("amount", ""), a.get("status", ""),
                a.get("proposal_id") or ""] for a in result.already], total="Total", empty="None."),
        Text("Notes", [line for line in [
            f"{sm['matches']} proposed match(es)" + (f" ({sm['split_matches']} split: one statement line to several "
                                                     "ledger lines or the reverse)" if sm["split_matches"] else "")
            + f"; {sm['exceptions']} statement exception(s)"
            + (f" ({sm['unverified']} unverifiable, excluded from the totals)" if sm["unverified"] else "")
            + f"; {sm['outstanding']} outstanding item(s); {sm['earlier']} line(s) matched earlier.",
            result.completeness,
            (f"{sm['undone']} earlier match(es) on this statement were undone through the Review Queue; the history "
             "is kept." if sm["undone"] else ""),
            "Matches are proposals until a named reviewer approves them in the Review Queue."] if line]),
        Table("Sign-off", [Col("", "text"), Col("Name", "text", 30), Col("Signature", "text", 30),
                           Col("Date", "text", 14)],
              [["Prepared by", prepared_by, "", ""], ["Reviewed by", "", "", ""]]),
    ])]
    return Report("Bank reconciliation workpaper", client_name, f"{start} to {end}" if start else "", prepared_by,
                  utc_label(generated_at), status, tone,
                  header_extra=[("Cash account", f"{result.account} {account_name}".strip()),
                                ("Statement", result.document_name)],
                  sheets=sheets, about=about_rows(checkpoint, ("Matching run at", utc_label(result.run_at))))


def export_workbook(ws: Workspace, result: ReconResult, actor: str, download_dir: Path) -> SavedExport:
    """Save the Excel workpaper in the client's folder (evidence copy, audited) and return it."""
    statuses, account_name = _context(ws, result)
    report = build_workbook(result, ws.name, statuses, actor, account_name, current_checkpoint(ws))
    return save_workbook(ws, _name(result, XLSX).rsplit(".", 1)[0], report, actor=actor,
                         action="reconciliation.report_saved", details=_details(result, XLSX),
                         download_dir=download_dir)

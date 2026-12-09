"""Trial balance (read-only): balances as of a date, or the activity of a period.

``build`` is pure: it formats rows the caller read with ``controls.ledger.trial_balance`` and states
how the period lock affects the figures. ``export_workbook`` saves the formatted Excel result
(audited, with checksum); ``render_csv`` remains as the plain-data form.

* **As of a date** (no start date): cumulative balances of every posted entry dated on or before the
  end date. This is the usual trial balance.
* **Period activity** (start and end date): the net movement of each account in that period.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from private_ledger.reports.exports import (SavedExport, csv_text, current_checkpoint, plain_amount, provenance_rows,
                                           safe_cell, save_audited, stamp)
from private_ledger.workspaces import Workspace

COLUMNS = ["Account code", "Account name", "Type", "Debit balance", "Credit balance"]


@dataclass
class TrialBalance:
    date_from: str | None
    date_to: str | None
    lock_date: str | None
    lines: list[dict] = field(default_factory=list)   # code, name, type, debit_cents, credit_cents (balances)
    total_debit: int = 0
    total_credit: int = 0

    @property
    def balanced(self) -> bool:
        return self.total_debit == self.total_credit

    @property
    def basis(self) -> str:
        if self.date_from:
            return f"Period activity from {self.date_from} to {self.date_to or 'the latest entry'}"
        return f"Balances as of {self.date_to}" if self.date_to else "Balances of every posted entry (all dates)"

    @property
    def lock_status(self) -> str:
        if not self.lock_date:
            return "No period lock is set: these figures can still change if entries are posted for these dates."
        if self.date_to and self.date_to <= self.lock_date:
            return (f"Final: every date shown is inside the locked period (locked through {self.lock_date}); "
                    "no entry can be added or changed there.")
        return (f"Period locked through {self.lock_date}. Dates after that are still open, so these figures can "
                "still change.")

    @property
    def final(self) -> bool:
        return bool(self.lock_date and self.date_to and self.date_to <= self.lock_date)


def build(rows, date_from: str | None = None, date_to: str | None = None,
          lock_date: str | None = None, include_zero: bool = False) -> TrialBalance:
    """Rows: code, name, type, debit_cents, credit_cents (sums of posted lines in the range)."""
    tb = TrialBalance(date_from or None, date_to or None, lock_date)
    for r in rows:
        net = r["debit_cents"] - r["credit_cents"]
        if not include_zero and not (r["debit_cents"] or r["credit_cents"]):
            continue
        line = {"code": r["code"], "name": r["name"], "type": r["type"],
                "debit_cents": net if net > 0 else 0, "credit_cents": -net if net < 0 else 0}
        tb.lines.append(line)
        tb.total_debit += line["debit_cents"]
        tb.total_credit += line["credit_cents"]
    return tb


def render_csv(tb: TrialBalance, client_name: str, prepared_by: str, generated_at: str, checkpoint: str = "") -> str:
    rows = provenance_rows("Trial balance", client_name, generated_at, checkpoint, tb.basis) + [
            ["Prepared by", safe_cell(prepared_by)],
            ["Basis", safe_cell(tb.basis)],
            ["Period lock", safe_cell(tb.lock_status)],
            ["Totals", "balanced" if tb.balanced else "NOT balanced: investigate before relying on it"],
            [],
            COLUMNS]
    for ln in tb.lines:
        rows.append([safe_cell(ln["code"]), safe_cell(ln["name"]), ln["type"],
                     plain_amount(ln["debit_cents"], blank_zero=True), plain_amount(ln["credit_cents"], blank_zero=True)])
    rows.append(["", "Total", "", plain_amount(tb.total_debit), plain_amount(tb.total_credit)])
    return csv_text(rows)


def export_csv(ws: Workspace, tb: TrialBalance, actor: str, download_dir: Path, generated_at: str) -> SavedExport:
    name = f"trial_balance_{(tb.date_to or 'all').replace('-', '')}_{stamp(generated_at)}.csv"
    return save_audited(ws, name, render_csv(tb, ws.name, actor, generated_at, current_checkpoint(ws)), actor=actor,
                        action="trial_balance.exported", download_dir=download_dir, details={
                            "basis": tb.basis, "date_from": tb.date_from, "date_to": tb.date_to,
                            "lock_date": tb.lock_date, "final": tb.final, "accounts": len(tb.lines),
                            "total_debit_cents": tb.total_debit, "total_credit_cents": tb.total_credit,
                            "balanced": tb.balanced})


# ------------------------------------------------------------------ Excel (the formatted export)
TYPE_ORDER = [("asset", "Assets"), ("liability", "Liabilities"), ("equity", "Equity"), ("revenue", "Revenue"),
              ("expense", "Expenses")]


def build_workbook(tb: TrialBalance, client_name: str, prepared_by: str, generated_at: str, checkpoint: str = ""):
    """The trial balance grouped by account type, with a bold subtotal per type and a grand total."""
    from private_ledger.reports.exports import about_rows, utc_label
    from private_ledger.reports.workbook import Col, Report, Sheet, Table
    known = {k for k, _ in TYPE_ORDER}
    groups = TYPE_ORDER + [(t, t.title()) for t in sorted({ln["type"] for ln in tb.lines} - known)]
    rows, bold = [], set()
    for key, label in groups:
        lines = [ln for ln in tb.lines if ln["type"] == key]
        if not lines:
            continue
        for ln in lines:
            rows.append([ln["code"], ln["name"], label, ln["debit_cents"] or None, ln["credit_cents"] or None])
        bold.add(len(rows))
        rows.append(["", f"Total {label.lower()}", "", sum(ln["debit_cents"] for ln in lines),
                     sum(ln["credit_cents"] for ln in lines)])
    table = Table("Trial balance", [Col("Account code", "text", 12), Col("Account name", "text", 34),
                                    Col("Type", "text", 12), Col("Debit", "amount"), Col("Credit", "amount")],
                  rows, total="Total", empty="No posted entries for these dates.", freeze=True, bold_rows=bold,
                  note="" if tb.balanced else "Debits and credits do not agree: investigate before relying on it.")
    status = ("Balanced: total debits equal total credits" if tb.balanced
              else "Not balanced: investigate before relying on it")
    return Report("Trial balance", client_name, tb.basis, prepared_by, utc_label(generated_at), status,
                  "good" if tb.balanced else "attention", header_extra=[("Period lock", tb.lock_status)],
                  sheets=[Sheet("Trial balance", [table])], about=about_rows(checkpoint))


def export_workbook(ws: Workspace, tb: TrialBalance, actor: str, download_dir: Path,
                    generated_at: str) -> SavedExport:
    from private_ledger.reports.exports import save_workbook
    stem = f"trial_balance_{(tb.date_to or 'all').replace('-', '')}_{stamp(generated_at)}"
    return save_workbook(ws, stem, build_workbook(tb, ws.name, actor, generated_at, current_checkpoint(ws)),
                         actor=actor, action="trial_balance.exported", download_dir=download_dir, details={
                             "basis": tb.basis, "date_from": tb.date_from, "date_to": tb.date_to,
                             "lock_date": tb.lock_date, "final": tb.final, "accounts": len(tb.lines),
                             "total_debit_cents": tb.total_debit, "total_credit_cents": tb.total_credit,
                             "balanced": tb.balanced})

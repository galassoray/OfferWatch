"""Close package: what a reviewer needs to close a period, read from the books (read-only).

* **Open items**: statement lines not in the books (marked when a drafted entry is waiting), pending reversals, high-severity findings, items
  that would fail their checks now, and what is waiting by kind.
* **Cash position** from POSTED entries only: for each cash account, the opening balance, money in,
  money out and the closing balance for the period; beside it, the closing balance of the latest
  bank statement reconciled for the period, the outstanding items and statement lines that explain
  the difference, and what is left unexplained (the standard bank reconciliation). Proposals waiting for review are
  counted separately and never included in a balance.
* **Suggested next actions**, in plain words, each saying where to do it.
* The **prioritized review list** (``controls.priority``), passed in.

Rendered on screen, as sections of the CSV packs, and as a PDF; every file is saved through
``reports.exports.save_audited``. Nothing here writes to the books or the queue.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from fpdf.enums import XPos, YPos

from private_ledger.agents import month_end
from private_ledger.controls import history
from private_ledger.controls.reconciliation import parse_signed_cents
from private_ledger.reports.exports import GENERATOR, INTEGRITY, safe_cell, utc_label
from private_ledger.workspaces import Workspace

CASH_WORDS = ("cash", "bank", "checking", "operating", "savings")


@dataclass
class CashPosition:
    account: str
    name: str
    opening_cents: int
    in_cents: int
    out_cents: int
    closing_cents: int
    statement_closing_cents: int | None = None     # latest reconciled statement for the period
    pending_count: int = 0                         # journal proposals waiting that touch this account
    pending_net_cents: int = 0                     # their effect if all were approved (not in any balance)
    outstanding_cents: int = 0                     # in the books, not yet on the statement (latest reconciliation)
    unrecorded_cents: int = 0                      # on the statement, not yet in the books (open lines)
    stale: bool = False                            # entries were posted to the account after the reconciliation

    @property
    def difference_cents(self) -> int | None:
        """Books minus statement, before explaining items."""
        return None if self.statement_closing_cents is None else self.closing_cents - self.statement_closing_cents

    @property
    def unexplained_cents(self) -> int | None:
        """The standard reconciliation: (statement + outstanding) - (books + statement lines not in the
        books). 0 = the difference is fully explained by timing items."""
        if self.statement_closing_cents is None or self.stale:
            return None
        return (self.statement_closing_cents + self.outstanding_cents) - (self.closing_cents + self.unrecorded_cents)


@dataclass
class OpenItems:
    unmatched: list[dict] = field(default_factory=list)
    pending_reversals: list[dict] = field(default_factory=list)     # {"proposal_id", "what"}
    high_notes: list[dict] = field(default_factory=list)            # {"proposal_id", "title"}
    blocked: list[dict] = field(default_factory=list)               # {"proposal_id", "what", "reason"}
    waiting: dict[str, int] = field(default_factory=dict)           # kind -> pending count
    unreconciled: list[str] = field(default_factory=list)           # cash accounts with no statement for the period


@dataclass
class ClosePackage:
    start: str
    end: str
    priority: list = field(default_factory=list)                    # controls.priority.PriorityItem
    open_items: OpenItems = field(default_factory=OpenItems)
    cash: list[CashPosition] = field(default_factory=list)
    next_actions: list[str] = field(default_factory=list)

    @property
    def headline(self) -> str:
        o = self.open_items
        waiting = sum(o.waiting.values())
        return (f"{waiting} item(s) waiting for review ({len(o.blocked)} to fix or reject first, "
                f"{len(o.high_notes)} high-severity finding(s)); {len(o.unmatched)} statement line(s) not in the books; "
                f"{len(o.pending_reversals)} reversal(s) waiting.")


def _money(cents: int | None) -> str:
    return "" if cents is None else f"{cents / 100:,.2f}"


def cash_account_codes(conn) -> list[tuple[str, str]]:
    """Active asset accounts named like cash or bank, plus any account a statement was reconciled to."""
    reconciled = {json.loads(r["details"]).get("account") for r in conn.execute(
        "SELECT details FROM audit_log WHERE action = 'agent.run' AND target = 'agent:reconciliation-matcher'")}
    out = []
    for r in conn.execute("SELECT code, name, type, active FROM accounts ORDER BY code"):
        named = r["type"] == "asset" and r["active"] and any(w in r["name"].lower() for w in CASH_WORDS)
        if named or r["code"] in reconciled:
            out.append((r["code"], r["name"]))
    return out


def cash_positions(conn, start: str, end: str) -> list[CashPosition]:
    runs = month_end.latest_reconciliations(conn, start, end)
    pending = [json.loads(r["payload"]) for r in conn.execute(
        "SELECT payload FROM proposals WHERE kind = 'journal_entry' AND status = 'pending'")]
    out = []
    for code, name in cash_account_codes(conn):
        act = history.account_activity(conn, code, start, end)
        count, net = 0, 0
        for p in pending:
            hits = [ln for ln in p.get("lines") or [] if isinstance(ln, dict) and str(ln.get("account")) == code]
            if hits:
                count += 1
                net += sum(_cents(ln.get("debit")) - _cents(ln.get("credit")) for ln in hits)
        run = runs.get(code) or {}
        outstanding = sum(parse_signed_cents(str(o.get("amount", "")).replace(" ", "")) or 0
                          for o in run.get("outstanding") or [])
        unrecorded = sum(parse_signed_cents(str(e.get("amount", "")).replace(" ", "")) or 0
                         for e in (month_end.open_lines(conn, run) if run else []))
        posted = history.last_posted_at(conn, code)
        stale = bool(run) and bool(posted) and posted > str(run.get("_ts") or "")
        out.append(CashPosition(code, name, act["opening"], act["debits"], act["credits"],
                                act["opening"] + act["debits"] - act["credits"],
                                run.get("statement_closing_cents"), count, net, outstanding, unrecorded, stale))
    return out


def _cents(text) -> int:
    try:
        whole, _, frac = str(text or "0").strip().partition(".")
        return int(whole or 0) * 100 + int((frac + "00")[:2]) * (-1 if str(text).strip().startswith("-") else 1)
    except ValueError:
        return 0


def open_items(ws: Workspace, start: str, end: str, priority: list) -> OpenItems:
    conn = ws.connect()
    try:
        items = OpenItems()
        runs = month_end.latest_reconciliations(conn, start, end)
        for acct, run in sorted(runs.items()):
            for e in month_end.open_lines(conn, run):
                items.unmatched.append({"account": acct, "document": e.get("document", ""), "date": e.get("date", ""),
                                        "description": e.get("description", ""), "amount": e.get("amount", ""),
                                        "category": e.get("category", ""),
                                        "explanation": e.get("explanation") or e.get("reason", "")})
        pending = [(r["id"], json.loads(r["payload"])) for r in conn.execute(
            "SELECT id, payload FROM proposals WHERE kind = 'journal_entry' AND status = 'pending'")]
        for u in items.unmatched:
            cents = parse_signed_cents(str(u["amount"]).replace(" ", "")) or 0
            side = "debit" if cents > 0 else "credit"
            u["drafted"] = next((pid for pid, p in pending for ln in p.get("lines") or []
                                 if isinstance(ln, dict) and str(ln.get("account")) == u["account"]
                                 and _cents(ln.get(side)) == abs(cents)), None)
        for r in conn.execute("SELECT kind, COUNT(*) AS n FROM proposals WHERE status = 'pending' GROUP BY kind"):
            items.waiting[r["kind"]] = r["n"]
        for code, _name in cash_account_codes(conn):
            if code not in runs:
                used = history.account_activity(conn, code, start, end)["lines"]
                if used:
                    items.unreconciled.append(code)
    finally:
        conn.close()
    for p in priority:
        if p.group == 1:
            items.blocked.append({"proposal_id": p.proposal_id, "what": p.what, "reason": p.reason})
        if p.kind == "review_note" and p.what.startswith("[high]"):
            items.high_notes.append({"proposal_id": p.proposal_id, "title": p.what.removeprefix("[high] ")})
        if p.kind == "journal_entry" and p.group == 3:
            items.pending_reversals.append({"proposal_id": p.proposal_id, "what": p.what})
    return items


def next_actions(pkg: ClosePackage) -> list[str]:
    """Plain-language next steps, in the order a reviewer should take them. Suggestions only."""
    o, acts = pkg.open_items, []
    if o.blocked:
        acts.append(f"Review Queue: reject or redo the {len(o.blocked)} item(s) that would fail their checks now "
                    "(top of the review order).")
    if o.high_notes:
        acts.append(f"Review Queue: decide on the {len(o.high_notes)} high-severity finding(s) before approving related "
                    "work.")
    if o.pending_reversals:
        acts.append(f"Review Queue: approve or reject the {len(o.pending_reversals)} reversal(s) waiting.")
    entries = o.waiting.get("journal_entry", 0)
    quick = sum(1 for p in pkg.priority if p.group == 5)
    if entries:
        acts.append(f"Review Queue: approve or reject {entries} journal entr{'y' if entries == 1 else 'ies'}"
                    + (f" ({quick} ready for a quick approval: strong citations)" if quick else "") + ".")
    matches = o.waiting.get("bank_match", 0) + o.waiting.get("bank_match_group", 0)
    if matches:
        acts.append(f"Review Queue: approve the {matches} bank match(es) that are right.")
    if o.unmatched:
        drafted = sum(1 for u in o.unmatched if u.get("drafted"))
        acts.append(f"Bank Reconciliation: {len(o.unmatched)} statement line(s) are not in the books yet"
                    + (f" ({drafted} already have a drafted entry waiting)" if drafted else "")
                    + ". After approving the entries, run Process end to end again so they are matched.")
    for c in pkg.cash:
        if c.stale:
            acts.append(f"Bank Reconciliation: entries were posted to account {c.account} after its statement was "
                        "last processed; run Process end to end again to refresh the reconciliation and the open "
                        "items.")
        elif c.unexplained_cents:
            acts.append(f"Bank Reconciliation: account {c.account} has an unexplained difference of "
                        f"{_money(c.unexplained_cents)} after outstanding items and statement lines not yet in the "
                        "books; find it before closing.")
    for code in o.unreconciled:
        acts.append(f"Bank Reconciliation: account {code} has postings in the period but no statement was reconciled; "
                    "upload its statement and process it.")
    notes = o.waiting.get("review_note", 0) - len(o.high_notes)
    if notes > 0:
        acts.append(f"Review Queue: acknowledge or dismiss the other {notes} finding(s).")
    if not acts:
        acts.append("Nothing is waiting and every statement line is matched. When you are satisfied, lock the period "
                    "yourself on Audit & Controls → Period lock (the app never locks it for you).")
    return acts


def default_period(ws: Workspace, today: str | None = None) -> tuple[str, str]:
    """The period a run without dates is about: the latest reconciled statement's period, else the
    month of the latest posted entry, else the current month."""
    from datetime import date
    conn = ws.connect()
    try:
        for r in conn.execute("SELECT details FROM audit_log WHERE action = 'agent.run' AND "
                              "target = 'agent:reconciliation-matcher' ORDER BY seq DESC"):
            d = json.loads(r["details"])
            if d.get("outcome") == "completed" and d.get("period_start") and d.get("period_end"):
                return d["period_start"], d["period_end"]
        last = history.latest_posted_date(conn)
    finally:
        conn.close()
    return month_end.month_bounds((last or today or date.today().isoformat())[:7])


def build_package(ws: Workspace, start: str, end: str, priority: list) -> ClosePackage:
    pkg = ClosePackage(start, end, list(priority))
    pkg.open_items = open_items(ws, start, end, pkg.priority)
    conn = ws.connect()
    try:
        pkg.cash = cash_positions(conn, start, end)
    finally:
        conn.close()
    pkg.next_actions = next_actions(pkg)
    return pkg


# ------------------------------------------------------------------ CSV sections and PDF
def csv_sections(pkg: ClosePackage, first: int = 1) -> list[list]:
    """Rows for: open items, cash position, next actions (numbered from ``first``)."""
    o = pkg.open_items
    rows = [[], [f"{first}. Open items"], ["Item", "Count", "Detail"],
            ["Waiting for review", sum(o.waiting.values()),
             safe_cell(", ".join(f"{n} {k.replace('_', ' ')}" for k, n in sorted(o.waiting.items())) or "none")],
            ["Fix or reject first", len(o.blocked), safe_cell("; ".join(f"#{b['proposal_id']} {b['what']}"
                                                                         for b in o.blocked[:10]))],
            ["High-severity findings", len(o.high_notes), safe_cell("; ".join(f"#{h['proposal_id']} {h['title']}"
                                                                             for h in o.high_notes[:10]))],
            ["Reversals waiting", len(o.pending_reversals), safe_cell("; ".join(
                f"#{r['proposal_id']} {r['what']}" for r in o.pending_reversals[:10]))],
            ["Statement lines not in the books", len(o.unmatched), safe_cell("; ".join(
                f"{u['date']} {u['description']} {u['amount']}"
                + (f" (entry drafted: #{u['drafted']})" if u.get("drafted") else "") for u in o.unmatched[:10]))],
            ["Cash accounts not reconciled", len(o.unreconciled), ", ".join(o.unreconciled)],
            [], [f"{first + 1}. Cash position ({pkg.start} to {pkg.end}, posted entries only)"],
            ["Account", "Name", "Opening", "Money in", "Money out", "Closing (books)", "Statement closing",
             "Books minus statement", "Outstanding (books, not on statement)",
             "Statement lines not in the books", "Unexplained difference", "Waiting proposals",
             "Their effect if approved (not in the balance)"]]
    rows += [[c.account, safe_cell(c.name), _money(c.opening_cents), _money(c.in_cents), _money(c.out_cents),
              _money(c.closing_cents), _money(c.statement_closing_cents), _money(c.difference_cents),
              _money(c.outstanding_cents) if c.statement_closing_cents is not None else "",
              _money(c.unrecorded_cents) if c.statement_closing_cents is not None else "",
              "re-run the reconciliation" if c.stale else _money(c.unexplained_cents), c.pending_count,
              _money(c.pending_net_cents) if c.pending_count else ""] for c in pkg.cash] or [["(no cash account)"]]
    rows += [[], [f"{first + 2}. Suggested next actions"], ["#", "Action"]]
    rows += [[n, safe_cell(a)] for n, a in enumerate(pkg.next_actions, 1)]
    return rows


def render_pdf(pkg: ClosePackage, *, title: str, client_name: str, prepared_by: str, generated_at: str,
               checkpoint: str = "", summary: str = "", run: str = "") -> bytes:
    from private_ledger.reports.recon_pdf import INK, MUTED, _Paper, _heading, _table, latin1

    pdf = _Paper(format="Letter", unit="mm")
    pdf.footer_text = f"{GENERATOR} · {client_name} · generated {utc_label(generated_at)}"
    pdf.set_title(latin1(f"{title} - {client_name}"))
    pdf.set_author(latin1(prepared_by or "Private Ledger AI"))
    pdf.set_creator("Private Ledger AI")
    pdf.set_margins(16, 14, 16)
    pdf.set_auto_page_break(True, margin=16)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 15)
    pdf.set_text_color(*INK)
    pdf.cell(0, 8, latin1(title), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(*MUTED)
    pdf.multi_cell(0, 4.4, latin1(f"{client_name} · period {pkg.start} to {pkg.end}" + (f" · run {run}" if run else "")
                                  + f" · prepared by {prepared_by} · {utc_label(generated_at)}"),
                   new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(*INK)
    pdf.ln(1)
    pdf.set_font("Helvetica", "", 9)
    pdf.multi_cell(0, 4.6, latin1(pkg.headline + (" " + summary if summary else "")), new_x=XPos.LMARGIN,
                   new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "B", 9)
    pdf.multi_cell(0, 4.6, latin1("Prepared for review. Nothing in this package was approved, posted or matched; "
                                  "every item waits in the Review Queue for a named reviewer."),
                   new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)
    _heading(pdf, "Suggested next actions")
    pdf.set_font("Helvetica", "", 9)
    for n, a in enumerate(pkg.next_actions, 1):
        pdf.multi_cell(0, 4.6, latin1(f"{n}. {a}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)
    _table(pdf, "Cash position (posted entries only)", ["Account", "Opening", "In", "Out", "Closing", "Statement",
                                                        "Difference"],
           [0.24, 0.12, 0.12, 0.12, 0.14, 0.13, 0.13],
           [[f"{c.account} {c.name}", _money(c.opening_cents), _money(c.in_cents), _money(c.out_cents),
             _money(c.closing_cents), _money(c.statement_closing_cents),
             "re-run" if c.stale else _money(c.unexplained_cents)] for c in pkg.cash], 12, "No cash account.")
    pdf.set_font("Helvetica", "I", 7.5)
    pdf.set_text_color(*MUTED)
    pdf.multi_cell(0, 3.6, latin1("Difference = unexplained difference after outstanding items (in the books, not yet "
                                  "on the statement) and statement lines not yet in the books; 0.00 = reconciled. "
                                  "Proposals waiting for review are not in any balance."),
                   new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(*INK)
    pdf.ln(1)
    o = pkg.open_items
    _table(pdf, "Statement lines not in the books", ["Account", "Date", "Description", "Amount", "Status"],
           [0.1, 0.13, 0.4, 0.13, 0.24],
           [[u["account"], u["date"], u["description"], u["amount"],
             f"entry drafted #{u['drafted']}" if u.get("drafted") else u["category"].replace("_", " ")]
            for u in o.unmatched], 14, "Every statement line is matched or waiting for review.")
    _table(pdf, "Suggested review order", ["#", "Proposal", "Group", "What", "Amount"],
           [0.06, 0.1, 0.22, 0.5, 0.12],
           [[p.rank, f"#{p.proposal_id}", p.group_name, p.what, getattr(p, "amount", "")] for p in pkg.priority],
           25, "Nothing is waiting for review.")
    pdf.ln(2)
    _heading(pdf, "Sign-off")
    pdf.set_font("Helvetica", "", 9)
    for label in ("Reviewed by", "Date"):
        pdf.cell(0, 8, latin1(f"{label}: ______________________________"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 7)
    pdf.set_text_color(*MUTED)
    pdf.multi_cell(0, 3.6, latin1(f"Integrity: {INTEGRITY} Audit checkpoint: {checkpoint or 'not available'}."),
                   new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    return bytes(pdf.output())

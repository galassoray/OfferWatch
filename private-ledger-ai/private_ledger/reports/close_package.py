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
import re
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
    document_id: int | None = None                 # the statement of the latest reconciliation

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
    outstanding: list[dict] = field(default_factory=list)           # in the books, not yet on a statement


@dataclass
class Readiness:
    """One scannable status for the close (computed in code, read-only)."""
    level: str          # empty | needs_documents | blocked | review | ready
    label: str          # "Needs Documents" | "Blocked by 3 Items" | "Ready for Review (12 Items)" | "Ready to Close"
    summary: str        # the reasons, in one or two sentences
    blocking: int = 0   # items that block the close outright
    to_review: int = 0  # items that only need a decision


@dataclass
class ClosePackage:
    start: str
    end: str
    priority: list = field(default_factory=list)                    # controls.priority.PriorityItem
    open_items: OpenItems = field(default_factory=OpenItems)
    cash: list[CashPosition] = field(default_factory=list)
    next_actions: list[str] = field(default_factory=list)
    blockers: list[dict] = field(default_factory=list)              # must be decided before closing
    nice: list[dict] = field(default_factory=list)                  # informational; close without them if you wish
    other_blockers: list[str] = field(default_factory=list)         # blockers that are not proposals
    aging: list[dict] = field(default_factory=list)                 # {"category", "0-7", ..., "amount"}
    as_of: str = ""
    coverage: list[str] = field(default_factory=list)               # statements that do not cover the period
    readiness: "Readiness | None" = None
    activity: int = -1               # entries posted, or waiting, dated in the period (-1: not counted)
    statements: int = 0              # bank statements reconciled for the period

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
    return history.cash_account_codes(conn)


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
                                run.get("statement_closing_cents"), count, net, outstanding, unrecorded, stale,
                                run.get("document_id")))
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
            for o in run.get("outstanding") or []:
                items.outstanding.append({"account": acct, "date": o.get("date", ""), "amount": o.get("amount", ""),
                                          "description": o.get("description") or o.get("memo", ""),
                                          "entry_id": o.get("journal_entry_id") or o.get("entry_id")})
            for e in month_end.open_lines(conn, run):
                items.unmatched.append({"account": acct, "document": e.get("document", ""), "date": e.get("date", ""),
                                        "description": e.get("description", ""), "amount": e.get("amount", ""),
                                        "category": e.get("category", ""),
                                        "explanation": e.get("explanation") or e.get("reason", ""),
                                        "document_id": e.get("document_id") or run.get("document_id"),
                                        "line_ref": e.get("line_ref", ""), "has_source": bool(e.get("chunk_id"))})
        def cents(u):
            return parse_signed_cents(str(u["amount"]).replace(" ", "")) or 0

        for u in items.unmatched:          # the same rule every drafting path uses (controls.history)
            others = [(cents(x), x["date"]) for x in items.unmatched if x is not u and x["account"] == u["account"]
                      and x["category"] == "not_in_books"]
            waiting = history.pending_entries_for_line(conn, u["account"], cents(u), u["date"], u["description"],
                                                       others)
            u["drafted"] = waiting[0] if waiting else None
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


BUCKETS = (("0-7 days", 0, 7), ("8-30 days", 8, 30), ("31-60 days", 31, 60), ("61+ days", 61, 10 ** 6))


def _days(a: str, b: str) -> int | None:
    from datetime import date
    try:
        return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days
    except (TypeError, ValueError):
        return None


def aging(pkg: ClosePackage) -> list[dict]:
    """Open items by days outstanding (as of the period end, or today if earlier)."""
    rows = []

    def add(category: str, items: list[tuple[int | None, int]]):
        row = {"category": category, **{b: 0 for b, _, _ in BUCKETS}, "count": 0, "amount_cents": 0}
        for days, cents in items:
            if days is None:
                continue
            for b, lo, hi in BUCKETS:
                if lo <= max(days, 0) <= hi:
                    row[b] += 1
            row["count"] += 1
            row["amount_cents"] += abs(cents)
        rows.append(row)

    add("Waiting for review (since proposed)", [(p.age_days, p.amount_cents) for p in pkg.priority])
    add("Statement lines not in the books (since the line date)",
        [(_days(u["date"], pkg.as_of), parse_signed_cents(str(u["amount"]).replace(" ", "")) or 0)
         for u in pkg.open_items.unmatched])
    add("Outstanding items: in the books, not yet on the statement (since the entry date)",
        [(_days(o["date"], pkg.as_of), parse_signed_cents(str(o["amount"]).replace(" ", "")) or 0)
         for o in pkg.open_items.outstanding])
    return rows


def tier(p, start: str, end: str) -> tuple[str, str]:
    """("blocker" | "nice", why) for a review item: blockers must be decided before the period closes."""
    if p.group == 1:
        return "blocker", "would fail its checks now"
    if p.judged:
        return "blocker", "needs your judgment"
    if p.severity == "high":
        return "blocker", "high-severity finding"
    if p.kind == "journal_entry":
        if p.date and not start <= p.date <= end:
            return "nice", "dated outside the period: check it belongs here, or leave it for its own period"
        return "blocker", "changes the period's figures"
    if p.kind in ("bank_match", "bank_match_group", "bank_unmatch"):
        return "blocker", "the reconciliation is not complete until it is decided"
    return "nice", "a finding to acknowledge or dismiss"


def _ids(items, n: int = 6) -> str:
    ids = [f"#{p.proposal_id}" for p in items]
    return (f"proposal{'s' if len(ids) > 1 else ''} " + ", ".join(ids[:n])
            + (f" and {len(ids) - n} more" if len(ids) > n else ""))


def next_actions(pkg: ClosePackage) -> list[str]:
    """The close, step by step, in the order a reviewer should take it. Suggestions only: every step
    is done by a person; the app never approves, posts, matches or locks."""
    o, pr, acts = pkg.open_items, pkg.priority, []

    def pick(cond):
        return [p for p in pr if cond(p)]

    fail = pick(lambda p: p.group == 1)
    if fail:
        acts.append(f"Review Queue: reject or redo the {len(fail)} item(s) that would fail their checks now "
                    f"({_ids(fail)}); they are at the top of the review order.")
    decide = pick(lambda p: p.group != 1 and (p.judged or p.severity == "high"))
    if decide:
        acts.append(f"Review Queue: decide the {len(decide)} finding(s) that need your judgment or are high "
                    f"severity ({_ids(decide)}). Each says what to check; approve an alternative entry drafted "
                    "beside it if one fits, or record the transaction by hand.")
    corr = pick(lambda p: p.group == 3)
    if corr:
        acts.append(f"Review Queue: approve or reject the {len(corr)} correction(s) ({_ids(corr)}): reversals and "
                    "undone matches.")
    care = pick(lambda p: p.group == 4)
    if care:
        acts.append(f"Review Queue: read the evidence check of the {len(care)} entr{'y' if len(care) == 1 else 'ies'} "
                    f"needing care ({_ids(care)}): moderate evidence or a possible duplicate.")
    quick = pick(lambda p: p.group == 5)
    if quick:
        acts.append(f"Review Queue: approve or reject the {len(quick)} entr{'y' if len(quick) == 1 else 'ies'} with "
                    f"strong citations ({_ids(quick)}); Approve several proposals at once is fastest (each is still "
                    "checked again).")
    matches = pick(lambda p: p.group == 6)
    if matches:
        acts.append(f"Review Queue: approve the {len(matches)} bank match(es) that are right ({_ids(matches)}).")
    if o.unmatched:
        drafted = sum(1 for u in o.unmatched if u.get("drafted"))
        acts.append(f"Bank Reconciliation: {len(o.unmatched)} statement line(s) are not in the books yet"
                    + (f" ({drafted} already have a drafted entry waiting)" if drafted else "")
                    + ". After approving the entries, run Process End to End again so they are matched.")
    for c in pkg.cash:
        if c.stale:
            acts.append(f"Bank Reconciliation: entries were posted to account {c.account} after its statement was "
                        "last processed; run Process End to End again to refresh the reconciliation and the open "
                        "items.")
        elif c.unexplained_cents:
            acts.append(f"Bank Reconciliation: account {c.account} has an unexplained difference of "
                        f"{_money(c.unexplained_cents)} after outstanding items and statement lines not yet in the "
                        "books; find it before closing.")
    for code in o.unreconciled:
        acts.append(f"Bank Reconciliation: account {code} has postings in the period but no statement was reconciled; "
                    "upload its statement and process it.")
    for gap in pkg.coverage:
        acts.append(f"Bank Reconciliation: {gap}; upload the next statement and process it.")
    other = pick(lambda p: p.kind == "review_note" and not p.judged and p.severity != "high" and p.group != 1)
    if other:
        acts.append(f"Review Queue: acknowledge or dismiss the other {len(other)} finding(s) ({_ids(other)}).")
    if not acts:
        acts.append("Nothing is waiting and every statement line is matched. When you are satisfied, lock the period "
                    "yourself on Audit & Controls → Period Lock (the app never locks it for you).")
    else:
        acts.append("Then download this package again for the file and, when nothing blocks the close, lock the "
                    "period yourself on Audit & Controls → Period Lock (the app never locks it for you).")
    return [f"Step {n}. {a}" for n, a in enumerate(acts, 1)]


def other_blockers(pkg: ClosePackage) -> list[str]:
    out = []
    for c in pkg.cash:
        if c.stale:
            out.append(f"Account {c.account}: entries posted after its statement was processed (run it again)")
        elif c.unexplained_cents:
            out.append(f"Account {c.account}: unexplained difference of {_money(c.unexplained_cents)}")
    out += [f"Account {code}: postings in the period but no statement reconciled" for code in pkg.open_items.unreconciled]
    undrafted = [u for u in pkg.open_items.unmatched if not u.get("drafted")]
    out += [f"Statement line {u['date']} {u['description']} {u['amount']} ({u['account']}): not in the books and no "
            "entry drafted" for u in undrafted[:10]]
    return out


def default_period(ws: Workspace, today: str | None = None) -> tuple[str, str]:
    """The period a run without dates is about, from the client's own records: the latest reconciled
    statement's period, else the month of the latest posted entry, else the month of the latest entry
    waiting for review (a client whose entries are not approved yet), else the current month."""
    from datetime import date
    conn = ws.connect()
    try:
        for r in conn.execute("SELECT details FROM audit_log WHERE action = 'agent.run' AND "
                              "target = 'agent:reconciliation-matcher' ORDER BY seq DESC"):
            d = json.loads(r["details"])
            if d.get("outcome") == "completed" and d.get("period_start") and d.get("period_end"):
                return d["period_start"], d["period_end"]
        last = history.latest_posted_date(conn) or history.latest_pending_date(conn)
    finally:
        conn.close()
    return month_end.month_bounds((last or today or date.today().isoformat())[:7])


def default_month(ws: Workspace, today: str | None = None) -> str:
    """The month (YYYY-MM) of ``default_period``: the default of the month-end checklist and pack."""
    return default_period(ws, today)[1][:7]


EMPTY_LABEL = "Nothing to Close for This Period"


def readiness(pkg: ClosePackage) -> Readiness:
    """Nothing to close > Needs documents > Blocked > Ready for review > Ready to close (the first that
    applies). A period with no entry (posted, or waiting and dated in it) and no processed statement is
    "Nothing to close": never "Ready to close" nor "Ready for review" for a month nobody has worked on."""
    if pkg.activity == 0 and pkg.statements == 0:
        return Readiness("empty", EMPTY_LABEL,
                         f"No entry is posted or waiting for {pkg.start} to {pkg.end}, and no bank statement was "
                         "processed for it. Choose the period this client's records cover, or upload this period's "
                         "documents and statements first.", 0, 0)
    o = pkg.open_items
    missing = [f"account {c} has postings in the period but no bank statement" for c in o.unreconciled]
    missing += pkg.coverage
    hard = [p for p in pkg.priority if p.group == 1 or p.judged or p.severity == "high"]
    hard_other = [c for c in pkg.cash if c.stale or c.unexplained_cents] + \
        [u for u in o.unmatched if not u.get("drafted")]
    decisions = len(pkg.blockers)
    if missing:
        return Readiness("needs_documents", "Needs Documents",
                         "Upload and process: " + "; ".join(missing) + ". The period cannot be reconciled without "
                         "them.", len(missing), decisions)
    if hard or hard_other:
        n = len(hard) + len(hard_other)
        return Readiness("blocked", f"Blocked by {n} Item{'s' if n != 1 else ''}",
                         f"{len(hard)} proposal(s) would fail their checks, need your judgment or are high severity"
                         + (f"; {len(hard_other)} reconciliation issue(s) (stale or unexplained figures, statement "
                            "lines with no entry)" if hard_other else "")
                         + f". Start with Home → Review high-priority items. {decisions} item(s) in all must be "
                         "decided before the close.", n, decisions)
    if decisions or pkg.priority:
        n = len(pkg.priority)
        return Readiness("review", f"Ready for Review ({n} Item{'s' if n != 1 else ''})",
                         f"Nothing needs research: {decisions} item(s) change the period's figures or complete the "
                         f"reconciliation, {n - decisions} are informational. Work down the suggested order.",
                         0, decisions)
    return Readiness("ready", "Ready to Close",
                     "Nothing is waiting, every statement line is matched and the cash reconciles. Lock the period "
                     "yourself on Audit & Controls → Period Lock when you are satisfied.", 0, 0)


def statement_coverage(conn, start: str, end: str) -> list[str]:
    """Cash accounts whose latest statement for the period ends before the period end (read-only)."""
    out = []
    for acct, run in sorted(month_end.latest_reconciliations(conn, start, end).items()):
        last = str(run.get("period_end") or "")
        if last and last < end:
            out.append(f"the latest statement for account {acct} ends {last}, before the period end {end}")
    return out


def build_package(ws: Workspace, start: str, end: str, priority: list, today: str | None = None) -> ClosePackage:
    from datetime import date
    pkg = ClosePackage(start, end, list(priority))
    pkg.as_of = min(end, today or date.today().isoformat())
    pkg.open_items = open_items(ws, start, end, pkg.priority)
    conn = ws.connect()
    try:
        pkg.cash = cash_positions(conn, start, end)
        pkg.coverage = statement_coverage(conn, start, end)
        pkg.activity = history.activity_in_period(conn, start, end)
        pkg.statements = len(month_end.latest_reconciliations(conn, start, end))
    finally:
        conn.close()
    for p in pkg.priority:
        t, why = tier(p, start, end)
        row = {"proposal_id": p.proposal_id, "rank": p.rank, "kind": p.kind, "what": p.what, "amount": p.amount,
               "why": why, "impact": p.impact}
        (pkg.blockers if t == "blocker" else pkg.nice).append(row)
    pkg.other_blockers = other_blockers(pkg)
    pkg.aging = aging(pkg)
    pkg.next_actions = next_actions(pkg)
    pkg.readiness = readiness(pkg)
    return pkg


# ------------------------------------------------------------------ CSV sections and PDF
def csv_sections(pkg: ClosePackage, first: int = 1) -> list[list]:
    """Rows for: open items, cash position, next actions (numbered from ``first``)."""
    o = pkg.open_items
    r = pkg.readiness
    rows = [[], ["Close readiness", r.label if r else "", safe_cell(r.summary if r else "")],
            [], [f"{first}. Open items"], ["Item", "Count", "Detail"],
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
    rows += [[], [f"{first + 3}. Blockers: decide these before the period closes"],
             ["Proposal #", "Review order", "Type", "What", "Amount", "Why it blocks", "What approving it will do"]]
    rows += [[b["proposal_id"], b["rank"], b["kind"].replace("_", " "), safe_cell(b["what"]), b["amount"],
              safe_cell(b["why"]), safe_cell(b["impact"])] for b in pkg.blockers] or [["(no proposal blocks the close)"]]
    rows += [["Also to resolve", "", "", safe_cell(x), "", "blocks the close", ""] for x in pkg.other_blockers]
    rows += [[], [f"{first + 4}. Nice to have: informational, the period can close without them"],
             ["Proposal #", "Review order", "Type", "What", "Amount", "Why", "What approving it will do"]]
    rows += [[n["proposal_id"], n["rank"], n["kind"].replace("_", " "), safe_cell(n["what"]), n["amount"],
              safe_cell(n["why"]), safe_cell(n["impact"])] for n in pkg.nice] or [["(none)"]]
    rows += [[], [f"{first + 5}. Aging of open items (days outstanding as of {pkg.as_of})"],
             ["Open item", *[b for b, _, _ in BUCKETS], "Count", "Amount"]]
    rows += [[a["category"], *[a[b] for b, _, _ in BUCKETS], a["count"], _money(a["amount_cents"])] for a in pkg.aging]
    return rows


def render_pdf(pkg: ClosePackage, *, title: str, client_name: str, prepared_by: str, generated_at: str,
               checkpoint: str = "", summary: str = "", run: str = "") -> bytes:
    from private_ledger.reports.recon_pdf import (INK, MUTED, _Paper, _heading, _table, frame, latin1, summary_box,
                                                  verification_note)

    pdf = _Paper(format="Letter", unit="mm")
    frame(pdf, title, client_name, f"{pkg.start} to {pkg.end}", utc_label(generated_at))
    pdf.set_title(latin1(f"{title} - {client_name}"))
    pdf.set_author(latin1(prepared_by or "Private Ledger AI"))
    pdf.set_creator("Private Ledger AI")
    pdf.set_margins(16, 16, 16)
    pdf.set_auto_page_break(True, margin=18)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 15)
    pdf.set_text_color(*INK)
    pdf.cell(0, 8, latin1(title), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(*MUTED)
    pdf.multi_cell(0, 4.4, latin1(f"Client: {client_name}   Period: {pkg.start} to {pkg.end}   Prepared by: "
                                  f"{prepared_by}   Generated: {utc_label(generated_at)}"),
                   new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(*INK)
    pdf.ln(2)
    r0 = getattr(pkg, "readiness", None)
    summary_box(pdf, f"The close package for {client_name}, {pkg.start} to {pkg.end}: what is ready, what still needs "
                     "a decision before the period closes, and the order to work in.",
                "Status", (f"{r0.label}. {pkg.headline}" if r0 else pkg.headline),
                (pkg.next_actions[0] if pkg.next_actions else "Nothing is waiting: lock the period when you are "
                 "satisfied (Audit & Controls -> Period Lock)."),
                {"ready": "good", "blocked": "attention", "needs_documents": "attention",
                 "empty": "info"}.get(getattr(r0, "level", ""),
                                                                                          "info"))
    pdf.ln(1)
    pdf.set_font("Helvetica", "", 9)
    pdf.multi_cell(0, 4.6, latin1(pkg.headline + (" " + summary if summary else "")), new_x=XPos.LMARGIN,
                   new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "B", 9)
    pdf.multi_cell(0, 4.6, latin1("Prepared for review. Nothing in this package was approved, posted or matched; "
                                  "every item waits in the Review Queue for a named reviewer."),
                   new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)
    if getattr(pkg, "readiness", None) is not None:
        r = pkg.readiness
        pdf.set_font("Helvetica", "B", 12)
        pdf.set_text_color(*READINESS_COLORS.get(r.level, INK))
        pdf.multi_cell(0, 6, latin1(f"Close readiness: {r.label}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(*INK)
        pdf.set_font("Helvetica", "", 9)
        pdf.multi_cell(0, 4.6, latin1(r.summary), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(2)
    _heading(pdf, "Suggested next actions")
    pdf.set_font("Helvetica", "", 9)
    for a in pkg.next_actions:
        pdf.multi_cell(0, 4.6, latin1(a), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)
    _items(pdf, f"Blockers: decide these before the period closes ({len(pkg.blockers) + len(pkg.other_blockers)})",
           pkg.blockers, pkg.other_blockers, limit=30)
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
    _table(pdf, "Aging of open items (days outstanding)", ["Open item", *[b for b, _, _ in BUCKETS], "Amount"],
           [0.4, 0.11, 0.11, 0.11, 0.11, 0.16],
           [[a["category"].split(" (")[0], *[a[b] for b, _, _ in BUCKETS], _money(a["amount_cents"])] for a in pkg.aging],
           5, "Nothing is open.")
    _items(pdf, f"Nice to have ({len(pkg.nice)})", pkg.nice, [], limit=20)
    _table(pdf, "Suggested review order", ["#", "Proposal", "Group", "What", "Amount"],
           [0.06, 0.1, 0.22, 0.5, 0.12],
           [[p.rank, f"#{p.proposal_id}", p.group_name, p.what, getattr(p, "amount", "")] for p in pkg.priority],
           25, "Nothing is waiting for review.")
    pdf.ln(2)
    _heading(pdf, "Sign-off")
    pdf.set_font("Helvetica", "", 9)
    for label in ("Reviewed by", "Date"):
        pdf.cell(0, 8, latin1(f"{label}: ______________________________"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    verification_note(pdf, checkpoint + (f"; prepared in automated run {run}" if run else ""))
    return bytes(pdf.output())


READINESS_COLORS = {"ready": (22, 120, 70), "review": (60, 90, 150), "blocked": (176, 70, 20),
                    "needs_documents": (150, 110, 20), "empty": (90, 100, 115)}


def _items(pdf, title: str, rows: list[dict], extra: list[str], limit: int) -> None:
    """A wrapped list: '#id what (amount) - why' then 'If approved: impact' (readable on paper)."""
    from private_ledger.reports.recon_pdf import INK, MUTED, _heading, latin1
    if pdf.get_y() > pdf.h - 45:
        pdf.add_page()
    _heading(pdf, title)
    if not rows and not extra:
        pdf.set_font("Helvetica", "", 8.5)
        pdf.set_text_color(*MUTED)
        pdf.cell(0, 5, "None.", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(*INK)
        pdf.ln(1.5)
        return
    for r in rows[:limit]:
        pdf.set_font("Helvetica", "B", 8.5)
        amount = r["amount"] if r["amount"] and r["amount"].replace(",", "") not in r["what"] else ""
        pdf.multi_cell(0, 4.2, latin1(f"#{r['proposal_id']}  {r['what']}" + (f"  ({amount})" if amount else "")
                                      + f"  - {r['why']}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_font("Helvetica", "", 8)
        pdf.set_text_color(*MUTED)
        pdf.multi_cell(0, 3.9, latin1(f"If approved: {r['impact']}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(*INK)
        pdf.ln(0.8)
    if len(rows) > limit:
        pdf.set_font("Helvetica", "I", 8)
        pdf.cell(0, 5, f"... and {len(rows) - limit} more: see the CSV package.", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    for x in extra:
        pdf.set_font("Helvetica", "B", 8.5)
        pdf.multi_cell(0, 4.2, latin1(f"Also to resolve: {x}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)


# ------------------------------------------------------------------ Excel workbook sections
def workbook_summary(pkg: ClosePackage) -> list:
    """Summary tab: readiness, next actions, open items and the cash position (formatted Excel)."""
    from private_ledger.reports.workbook import Col, Facts, Table
    o, r = pkg.open_items, pkg.readiness
    blocks = []
    if r is not None:
        blocks.append(Facts("Close readiness", [("Status", r.label, "text", True), ("Why", r.summary, "text", False)],
                            value_col=1))
    blocks.append(Table("Suggested next actions", [Col("Action", "wrap", 100)],
                        [[f"{n}. {a}"] for n, a in enumerate(pkg.next_actions, 1)], empty="Nothing to do."))
    blocks.append(Table("Open items", [Col("Item", "wrap", 34), Col("Count", "int", 8), Col("Detail", "wrap", 70)], [
        ["Waiting for review", sum(o.waiting.values()),
         ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in sorted(o.waiting.items())) or "none"],
        ["Fix or reject first", len(o.blocked), "; ".join(f"#{b['proposal_id']} {b['what']}" for b in o.blocked[:10])],
        ["High-severity findings", len(o.high_notes), "; ".join(f"#{h['proposal_id']} {h['title']}"
                                                                 for h in o.high_notes[:10])],
        ["Reversals waiting", len(o.pending_reversals), "; ".join(f"#{x['proposal_id']} {x['what']}"
                                                                  for x in o.pending_reversals[:10])],
        ["Statement lines not in the books", len(o.unmatched), "; ".join(
            f"{u['date']} {u['description']} {u['amount']}" + (f" (entry drafted: #{u['drafted']})" if u.get("drafted")
                                                               else "") for u in o.unmatched[:10])],
        ["Cash accounts not reconciled", len(o.unreconciled), ", ".join(o.unreconciled)]]))
    measures = [("Opening", lambda c: c.opening_cents), ("Money in", lambda c: c.in_cents),
                ("Money out", lambda c: c.out_cents),
                ("Closing (books)", lambda c: c.closing_cents),
                ("Statement closing", lambda c: c.statement_closing_cents),
                ("Books minus statement", lambda c: c.difference_cents),
                ("Outstanding (in the books, not on the statement)",
                 lambda c: c.outstanding_cents if c.statement_closing_cents is not None else None),
                ("Statement lines not in the books",
                 lambda c: c.unrecorded_cents if c.statement_closing_cents is not None else None),
                ("Unexplained difference", lambda c: "re-run the reconciliation" if c.stale else c.unexplained_cents),
                ("Proposals waiting (not in any balance)", lambda c: f"{c.pending_count} waiting"),
                ("Their effect if approved", lambda c: c.pending_net_cents if c.pending_count else None)]
    cols = [Col("Measure", "wrap", 34)] + [Col(f"{c.account} {c.name}", "amount", 18) for c in pkg.cash]
    rows = [[label] + [fn(c) for c in pkg.cash] for label, fn in measures] if pkg.cash else []
    blocks.append(Table(f"Cash position ({pkg.start} to {pkg.end}, posted entries only)", cols, rows,
                        empty="No cash account.", bold_rows={3, 8},
                        note="Unexplained difference = what remains after outstanding items and statement lines not "
                             "yet in the books; 0.00 means reconciled. Proposals waiting for review are not in any "
                             "balance."))
    return blocks


def workbook_decisions(pkg: ClosePackage) -> list:
    """Review-order tab: blockers and nice-to-have items, with what approving each will do."""
    from private_ledger.reports.workbook import Col, Table

    def cols():
        return [Col("Review item #", "int", 9), Col("Order", "int", 7), Col("Type", "wrap", 13),
                Col("What", "wrap", 32), Col("Amount", "amount"), Col("Why", "wrap", 28),
                Col("What approving it will do", "wrap", 34)]

    def rows(items):
        return [[b["proposal_id"], b["rank"], b["kind"].replace("_", " "), b["what"], b["amount"], b["why"],
                 b["impact"]] for b in items]

    blockers = rows(pkg.blockers) + [["", "", "also to resolve", x, "", "blocks the close", ""]
                                     for x in pkg.other_blockers]
    return [Table("Blockers: decide these before the period closes", cols(), blockers,
                  empty="No proposal blocks the close."),
            Table("Nice to have: informational, the period can close without them", cols(), rows(pkg.nice))]


def workbook_aging(pkg: ClosePackage):
    from private_ledger.reports.workbook import Col, Table
    return Table(f"Aging of open items (days outstanding as of {pkg.as_of})",
                 [Col("Open item", "wrap", 34), *[Col(b, "int", 10) for b, _, _ in BUCKETS], Col("Count", "int", 8),
                  Col("Amount", "amount")],
                 [[a["category"], *[a[b] for b, _, _ in BUCKETS], a["count"], a["amount_cents"]] for a in pkg.aging],
                 empty="Nothing is open.")


_RUN_ID = re.compile(r"\s+[0-9a-f]{8,}$")   # the run id is in "About this file"


def workbook_review_order(priority: list, with_amount: bool = True):
    from private_ledger.reports.workbook import Col, Table
    cols = [Col("Order", "int", 7), Col("Review item #", "int", 9), Col("Group", "wrap", 15), Col("Type", "wrap", 13),
            Col("What", "wrap", 34)]
    if with_amount:
        cols += [Col("Amount", "amount"), Col("High priority", "text", 9)]
    cols += [Col("Prepared by", "wrap", 15), Col("Why here", "wrap", 30)]
    rows = []
    for p in priority:
        row = [p.rank, p.proposal_id, p.group_name, p.kind.replace("_", " "), p.what]
        if with_amount:
            row += [getattr(p, "amount_cents", 0) or None, "yes" if p.high else ""]
        rows.append(row + [_RUN_ID.sub("", p.origin or ""), p.reason])
    return Table("Suggested review order (the Review Queue, in this order)", cols, rows, empty="Nothing is waiting.",
                 freeze=True)


def workbook_findings(findings: list):
    from private_ledger.reports.workbook import Col, Table
    return Table("Findings raised by this run (review notes)",
                 [Col("Severity", "status", 9), Col("Review note #", "int", 12), Col("Finding", "wrap", 60)],
                 [[f.severity.capitalize(), f.proposal_id or "already raised", f.title] for f in findings], empty="None.")


def workbook_outside(outside: list):
    from private_ledger.reports.workbook import Col, Table
    return Table("Prepared entries dated outside the period (check they belong here)",
                 [Col("Review item #", "int", 9), Col("Date", "date"), Col("Memo", "wrap", 60)],
                 [[o["proposal_id"], o["date"], o["memo"]] for o in outside], empty="None.")


def workbook_documents(assemblies: list, outcomes: list, statements: list, refreshed=(), workpapers=()) -> list:
    """Documents tab: what each new document and bank statement became (review items are proposals)."""
    from private_ledger.reports.workbook import Col, Table

    def ids(values):
        return ", ".join(f"#{v}" for v in values)

    docs = [[" + ".join(a.names) or " + ".join(f"#{d}" for d in a.document_ids),
             "assembled into one entry" if a.status == "proposed" else f"assembly {a.status}", "related documents",
             ids(a.proposal_ids), a.message[:300]] for a in assemblies]
    docs += [[o.name, o.status_text, o.doc_type.replace("_", " "),
              ", ".join([f"#{p}" for p in o.proposal_ids] + ([f"note #{o.note_proposal_id}"] if o.note_proposal_id
                                                             else [])), o.message[:300]] for o in outcomes]
    stmts = [[s.name, s.status, ids(s.proposal_ids), s.message[:300]] for s in statements]
    stmts += [[name, "processed again (entries approved since)", ids(pr.proposal_ids), pr.message[:300]]
              for _, name, pr in refreshed]
    stmts += [[w.saved.name, "Workpaper saved in the client's folder", "", "Reconciliation workpaper for the review "
               "file (its checksum is in the audit trail)."] for w in workpapers]
    return [Table("Documents", [Col("Document", "wrap", 28), Col("Result", "wrap", 22), Col("Type", "text", 16),
                                Col("Review items", "wrap", 14), Col("Notes", "wrap", 44)], docs,
                  empty="No new documents."),
            Table("Bank statements", [Col("Statement", "wrap", 28), Col("Result", "wrap", 22),
                                      Col("Review items", "wrap", 16), Col("Notes", "wrap", 44)], stmts,
                  empty="No new statements.")]


def workbook_sheets(pkg: ClosePackage | None, *, summary: list[str], priority: list, with_amount: bool = True,
                    findings: list | None = None, outside: list | None = None, extra: list | None = None) -> list:
    """The standard tabs of every close / preparation workbook: Summary, Review order, Decisions, then
    the export's own tabs (``extra``)."""
    from private_ledger.reports.workbook import Sheet, Text
    first = [Text("Summary", [line for line in summary if line])]
    if pkg is not None:
        first += workbook_summary(pkg) + [workbook_aging(pkg)]
    review = [workbook_review_order(priority, with_amount)]
    if findings is not None:
        review.append(workbook_findings(findings))
    if outside is not None:
        review.append(workbook_outside(outside))
    sheets = [Sheet("Summary", first), Sheet("Review order", review)]
    if pkg is not None:
        sheets.append(Sheet("Decisions", workbook_decisions(pkg)))
    return sheets + list(extra or [])


def readiness_status(pkg: ClosePackage | None, fallback: str = "") -> tuple[str, str]:
    """The header Status line of a close workbook and its tone."""
    r = pkg.readiness if pkg is not None else None
    if r is None:
        return fallback, "info"
    return r.label, {"ready": "good", "review": "info", "empty": "info"}.get(r.level, "attention")

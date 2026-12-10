"""Month-end checklist: the open items of one client for one month, as a readable report.

Deterministic and read-only: it looks at the review queue, the latest reconciliation of each cash
account, review notes, reversals, balances at month end, documents, the audit trail and the period
lock, and lists each item as done, open or needing attention, with where to fix it.

Optional and user-triggered: ``queue_notes_for_open_items`` raises one review note per item that
needs attention (each a ``review_note`` proposal; a finding already raised is not repeated). It
never approves, posts, matches or locks anything.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from private_ledger.agents import runctx
from private_ledger.agents.journal_drafter import read_chart
from private_ledger.agents.proposals import submit_review_note
from private_ledger.controls import audit, history
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.reconciliation import account_balance_cents, statement_line_status, validate_bank_proposal
from private_ledger.controls.review_notes import fingerprint, note_context, raised_findings, validate_review_note
from private_ledger.controls.validation import validate_journal_entry
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace

AGENT_NAME = "month-end-checklist"
DONE, OPEN, ATTENTION = "done", "open", "attention"
SUSPENSE = re.compile(r"uncategori[sz]ed|suspense|ask my accountant|clearing", re.I)
CASHY = re.compile(r"cash|bank|checking|savings|operating", re.I)


@dataclass
class Item:
    key: str
    title: str
    status: str
    detail: str
    where: str = ""                 # tab to open
    count: int = 0


@dataclass
class Checklist:
    month: str
    month_end: str
    items: list[Item] = field(default_factory=list)

    def by_status(self, status: str) -> list[Item]:
        return [i for i in self.items if i.status == status]


def month_bounds(month: str) -> tuple[str, str]:
    first = date.fromisoformat(f"{month}-01")
    nxt = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return first.isoformat(), (nxt - timedelta(days=1)).isoformat()


def _money(c: int) -> str:
    return f"{c / 100:,.2f}"


def latest_reconciliations(conn, start: str, end: str) -> dict[str, dict]:
    """account -> details of its latest completed reconciliation run covering any part of start..end."""
    runs = {}
    for r in conn.execute("SELECT seq, ts, details FROM audit_log WHERE action = 'agent.run' AND "
                          "target = 'agent:reconciliation-matcher' ORDER BY seq"):
        d = {**json.loads(r["details"]), "_ts": r["ts"]}
        if d.get("outcome") == "completed" and (d.get("period_end") or "") >= start and \
                (d.get("period_start") or "9999") <= end:
            runs[d.get("account")] = d
    return runs


def open_lines(conn, run: dict) -> list[dict]:
    """Statement lines of a reconciliation run that are still not matched or waiting for review."""
    status = statement_line_status(conn, run.get("document_id"))
    return [e for e in run.get("exceptions", []) if e.get("line_ref") not in status
            and not str(e.get("reason", "")).startswith("not verifiable")]


def unmatched_statement_lines(ws: Workspace, month: str) -> list[dict]:
    """Every statement line still open for the month, across cash accounts (read-only)."""
    start, end = month_bounds(month)
    conn = ws.connect()
    try:
        out = []
        for acct, run in sorted(latest_reconciliations(conn, start, end).items()):
            for e in open_lines(conn, run):
                out.append({"account": acct, "document": e.get("document", ""), "date": e.get("date", ""),
                            "description": e.get("description", ""), "amount": e.get("amount", ""),
                            "category": e.get("category", ""), "explanation": e.get("explanation") or e.get("reason", "")})
        return out
    finally:
        conn.close()


def build_checklist(ws: Workspace, month: str, now: str | None = None) -> Checklist:
    start, end = month_bounds(month)
    now = now or datetime.now(timezone.utc).isoformat()
    cl = Checklist(month, end)
    add = cl.items.append
    conn = ws.connect()
    try:
        pending = conn.execute("SELECT id, kind, created_at, payload, citations FROM proposals WHERE status = 'pending' "
                               "ORDER BY id").fetchall()
        chart, lock = read_chart(ws), get_period_lock(conn)

        # 1-2. review queue
        if pending:
            oldest = min(r["created_at"] for r in pending)
            age = (datetime.fromisoformat(now[:19]) - datetime.fromisoformat(oldest[:19])).days
            add(Item("queue", "Clear the review queue", OPEN, f"{len(pending)} proposal(s) waiting; the oldest is "
                     f"{age} day(s) old.", "review", len(pending)))
        else:
            add(Item("queue", "Clear the review queue", DONE, "Nothing is waiting for review.", "review"))
        failing = []
        for r in pending:
            payload = json.loads(r["payload"])
            if r["kind"] == "journal_entry":
                ok = validate_journal_entry(payload, chart, lock).ok
            elif r["kind"] == "review_note":
                ok = validate_review_note(payload, note_context(conn, payload)).ok
            else:
                ok = validate_bank_proposal(conn, r["kind"], payload).ok
            if not ok:
                failing.append(r["id"])
        add(Item("failing", "Pending proposals still pass their checks", ATTENTION if failing else DONE,
                 (f"Proposal(s) #{', #'.join(map(str, failing))} would be blocked now (for example by the period lock "
                  "or a changed chart): reject or redo them.") if failing else "Every pending proposal passes its "
                 "checks as of now.", "review", len(failing)))

        # 3. bank reconciliations
        entries = history.posted_entry_details(conn, start, end)
        cash = sorted({ln["account"] for e in entries for ln in e["lines"]
                       if ln["type"] == "asset" and CASHY.search(ln["name"] or "")})
        runs = latest_reconciliations(conn, start, end)
        for acct in cash:
            run = runs.get(acct)
            if run is None:
                add(Item(f"recon:{acct}", f"Reconcile account {acct}", OPEN,
                         f"Account {acct} has activity in {month} but no bank statement covering it was reconciled.",
                         "recon"))
                continue
            open_exc = open_lines(conn, run)
            text = (f"Statement {run.get('period_start')} to {run.get('period_end')}: {len(open_exc)} exception(s) "
                    "still open.")
            add(Item(f"recon:{acct}", f"Reconcile account {acct}", ATTENTION if open_exc else DONE, text, "recon",
                     len(open_exc)))

        # 4-5. review notes and reversals
        notes = [r for r in pending if r["kind"] == "review_note"]
        high = [r for r in notes if json.loads(r["payload"]).get("severity") == "high"]
        add(Item("notes", "Resolve review notes", ATTENTION if high else OPEN if notes else DONE,
                 f"{len(notes)} review note(s) waiting ({len(high)} high)." if notes else "No review notes waiting.",
                 "review", len(notes)))
        reversals = [r for r in pending if r["kind"] == "journal_entry" and '"reversal_of"' in (r["citations"] or "")]
        add(Item("reversals", "Post or reject pending reversals", OPEN if reversals else DONE,
                 f"{len(reversals)} reversal(s) of earlier entries waiting." if reversals else "No reversals waiting.",
                 "review", len(reversals)))

        # 6-7. balances at month end
        accounts = conn.execute("SELECT code, name, type FROM accounts").fetchall()
        suspense = [(a["code"], a["name"], account_balance_cents(conn, a["code"], end)) for a in accounts
                    if SUSPENSE.search(a["name"] or "")]
        suspense = [s for s in suspense if s[2]]
        add(Item("suspense", "Clear uncategorized / suspense balances", ATTENTION if suspense else DONE,
                 "; ".join(f"{c} {n}: {_money(b)}" for c, n, b in suspense) if suspense else
                 "No balance left in holding accounts.", "journal", len(suspense)))
        negative = [(a["code"], account_balance_cents(conn, a["code"], end)) for a in accounts
                    if a["type"] == "asset" and CASHY.search(a["name"] or "")]
        negative = [n for n in negative if n[1] < 0]
        add(Item("cash", "Cash is not negative at month end", ATTENTION if negative else DONE,
                 "; ".join(f"{c}: {_money(b)}" for c, b in negative) if negative else "No cash account is overdrawn.",
                 "audit", len(negative)))

        # 8. documents
        docs = history.document_usage(conn)
        unreadable = [d for d in docs if d["status"] != "indexed"]
        add(Item("documents", "Every document is searchable", ATTENTION if unreadable else DONE,
                 ", ".join(d["name"] for d in unreadable) + " cannot be read by the agents." if unreadable else
                 f"All {len(docs)} document(s) are searchable.", "docs", len(unreadable)))

        # 9. anomaly review
        scans = [r for r in conn.execute("SELECT ts FROM audit_log WHERE action = 'agent.run' AND "
                                         "target = 'agent:anomaly-reviewer' AND ts >= ? ORDER BY seq", (start,))]
        add(Item("anomaly", "Run the anomaly review", DONE if scans else OPEN,
                 f"Last run {scans[-1]['ts'][:10]}." if scans else "Not run yet for this month.", "close"))

        # 10. audit trail
        chk = audit.verify_chain(conn)
        add(Item("audit", "Audit trail verified", DONE if chk.ok else ATTENTION,
                 f"{chk.events} events, every hash checked." if chk.ok else f"BROKEN at event #{chk.first_bad_seq}.",
                 "audit"))

        # 11. period lock
        locked = bool(lock and lock >= end)
        add(Item("lock", f"Lock {month} once everything above is done", DONE if locked else OPEN,
                 f"Locked through {lock}." if locked else (f"Locked only through {lock}." if lock else "No period lock "
                 "set.") + " Lock it in Audit & Controls → Period Lock after review.", "audit"))
    finally:
        conn.close()
    return cl


def run_month_end(ws: Workspace, month: str, *, actor: str, now: str | None = None) -> Checklist:
    try:
        cl = build_checklist(ws, month, now)
    except Exception as exc:          # a failed run is recorded too, then reported on screen
        _record(ws, actor, Checklist(month, ""), "error", [], f"The checklist could not be built: {exc}")
        raise
    _record(ws, actor, cl, "completed", [])
    return cl


def queue_notes_for_open_items(ws: Workspace, cl: Checklist, *, actor: str) -> list[int]:
    """One review note per item needing attention (not repeated if already raised)."""
    conn = ws.connect()
    try:
        raised = raised_findings(conn)
    finally:
        conn.close()
    ids = []
    for item in cl.by_status(ATTENTION):
        payload = {"title": f"{cl.month}: {item.title}", "severity": "high" if item.key in ("audit", "cash") else "medium",
                   "finding": item.detail if len(item.detail) >= 10 else f"{item.title}: {item.detail}",
                   "rule": f"month_end:{item.key}", "entry_ids": [], "document_ids": [], "period": cl.month,
                   "suggested_action": f"Open the {item.where or 'relevant'} tab and resolve it before locking {cl.month}."}
        if fingerprint(payload) in raised:
            continue
        ids.append(submit_review_note(ws, AGENT_NAME, payload, f"Month-end checklist for {cl.month}: {item.detail}"[:1000]))
    _record(ws, actor, cl, "proposed" if ids else "completed", ids)
    return ids


def _record(ws, actor, cl: Checklist, outcome: str, ids: list[int], error: str = "") -> None:
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "agent.run", f"agent:{AGENT_NAME}", {**runctx.tag(),
                "instruction": f"Month-end checklist for {cl.month}", "outcome": outcome, "proposal_ids": ids,
                "sources": ["books: review queue, reconciliations, balances, documents, audit trail, period lock"],
                "exceptions": [], "items": [{"key": i.key, "status": i.status, "count": i.count} for i in cl.items],
                "message": error or f"{len(cl.by_status(DONE))} done, {len(cl.by_status(OPEN))} open, "
                                    f"{len(cl.by_status(ATTENTION))} need attention"})
    finally:
        conn.close()

"""One-click actions: where the app has already diagnosed a specific, safe next step, one click
queues the proposal for it. Every action ENQUEUES ONLY, through the same paths a person or an agent
already uses; none approves, posts, records or undoes a match, or changes posted data.

======================================  ====================================================  =================
Action (``act:...``)                     What it queues                                        Through
======================================  ====================================================  =================
``draft_line:DOC:ACCOUNT:LINE``          a journal entry for one statement line that is        journal drafter
                                         missing from the books (statement-line mode: same     (validator, evidence,
                                         amount, direction and date window, cites the line)    duplicate checks)
``draft_missing:DOC:ACCOUNT``            one entry per line of that statement missing from     exception drafter
                                         the books
``sketch_line:DOC:ACCOUNT:LINE``         up to two alternatives from the client's history      alternative sketcher
``draft_doc:DOC``                        the entries one document supports                     journal drafter
``sketch_doc:DOC``                       up to two alternatives from history for a document    alternative sketcher
``reverse:ENTRY:NOTE``                   the reversal of a posted entry a finding questions    controls.corrections
                                         (dated the entry's date, or the first open day)       .propose_reversal
``anomaly:YYYY-MM``                      review notes from the anomaly review of a month       anomaly reviewer
``process:DOC:ACCOUNT``                  the statement processed end to end again              statement processor
======================================  ====================================================  =================

``available`` says, read-only, whether an action is safe NOW (and why not); screens show an action
only when it is, and ``perform`` checks again at click time, so a stale button cannot do anything
unsafe (for example draft a line that was drafted or matched in the meantime, draft a line dated
inside the period lock, or reverse an entry that already has a reversal).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta

from private_ledger import navigation as nav
from private_ledger.agents import month_end
from private_ledger.controls import history
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.reconciliation import (
    parse_signed_cents,
    statement_line_status,
)

NAMES = {"draft_line": "Draft entry for this line", "draft_missing": "Draft entries for the missing lines",
         "sketch_line": "Draft alternative from history", "draft_doc": "Draft entries from this document",
         "sketch_doc": "Draft alternative from history", "reverse": "Prepare reversal",
         "anomaly": "Run the anomaly review", "process": "Process the statement again"}


@dataclass
class ActionResult:
    ok: bool
    message: str
    proposal_ids: list[int] = field(default_factory=list)


def target(name: str, *args) -> str:
    return "act:" + ":".join([name, *map(str, args)])


# ------------------------------------------------------------------ read-only lookups
def latest_run_for(conn, document_id: int, account: str) -> dict | None:
    """The latest completed reconciliation of ``document_id`` against ``account`` (from the audit trail)."""
    for r in conn.execute("SELECT ts, details FROM audit_log WHERE action = 'agent.run' AND "
                          "target = 'agent:reconciliation-matcher' ORDER BY seq DESC"):
        d = json.loads(r["details"])
        if d.get("outcome") == "completed" and d.get("document_id") == int(document_id) and d.get("account") == account:
            return {**d, "_ts": r["ts"]}
    return None


def statement_line(conn, document_id: int, account: str, line_ref: str) -> dict | None:
    run = latest_run_for(conn, document_id, account)
    if not run:
        return None
    return next((e for e in run.get("exceptions") or [] if str(e.get("line_ref")) == str(line_ref)), None)


def _line_cents(line: dict) -> int:
    return parse_signed_cents(str(line.get("amount", "")).replace(" ", "")) or 0


def drafted_for_line(conn, line: dict, account: str, others: list[dict] | None = None) -> int | None:
    """A pending journal proposal that already records this statement line on the cash account
    (``controls.history.pending_entries_for_line``: same account, absolute amount or a split combination,
    matching window). ``others``: the statement's other open lines."""
    ids = history.pending_entries_for_line(
        conn, account, _line_cents(line), str(line.get("date") or ""), str(line.get("description") or ""),
        [(_line_cents(o), str(o.get("date") or "")) for o in (others or []) if o is not line
         and str(o.get("line_ref")) != str(line.get("line_ref"))])
    return ids[0] if ids else None


def _open_lines(conn, document_id: int, account: str) -> list[dict]:
    run = latest_run_for(conn, int(document_id), account)
    return [e for e in month_end.open_lines(conn, run) if e.get("category") == "not_in_books"] if run else []


def _reversal_state(conn, entry_id: int) -> str | None:
    from private_ledger.controls.corrections import reversal_links
    for link in reversal_links(conn).get(int(entry_id), []):
        return (f"a reversal is already waiting as proposal #{link['proposal_id']}" if link["status"] == "pending"
                else f"it was already reversed by journal entry #{link['journal_entry_id']}")
    return None


def _locked(conn, line: dict) -> bool:
    """The statement line is dated inside the period lock (an entry for it would be refused there)."""
    lock = get_period_lock(conn)
    return bool(lock and str(line.get("date") or "") and str(line.get("date")) <= lock)


def reversal_date(conn, entry_date: str) -> str:
    """The entry's own date, or the first day after the period lock if that date is locked."""
    lock = get_period_lock(conn)
    if lock and entry_date <= lock:
        return (date.fromisoformat(lock) + timedelta(days=1)).isoformat()
    return entry_date


# ------------------------------------------------------------------ availability (read-only)
def available(ws, act: str) -> tuple[bool, str]:
    kind, args = nav.parse(act)
    if kind != "act" or not args:
        return False, "not an action"
    name, a = args[0], args[1:]
    conn = ws.connect()
    try:
        if name in ("draft_line", "sketch_line") and len(a) == 3 and a[0].isdigit():
            line = statement_line(conn, int(a[0]), a[1], a[2])
            if line is None:
                return False, "the statement line is not in the latest reconciliation of this statement"
            if str(line.get("line_ref")) in statement_line_status(conn, int(a[0])):
                return False, "the line is already matched or a match is waiting for review"
            if line.get("category") != "not_in_books":
                return False, ("the line points at an existing entry: correct that entry instead (a new entry would "
                               "count it twice)")
            if not line.get("chunk_id"):
                return False, "the line has no cited source in the statement"
            if _locked(conn, line):
                return False, (f"the line is dated {line.get('date')}, inside the locked period (locked through "
                               f"{get_period_lock(conn)}); no entry can be proposed there")
            pid = drafted_for_line(conn, line, a[1], _open_lines(conn, int(a[0]), a[1]))
            if pid:
                return False, history.already_waiting_message([pid]).replace("An entry", "an entry", 1)
            return True, ""
        if name in ("draft_missing", "process") and len(a) == 2 and a[0].isdigit():
            run = latest_run_for(conn, int(a[0]), a[1])
            if run is None:
                return False, "this statement has not been reconciled against that account yet"
            if name == "process":
                return True, ""
            lines = month_end.open_lines(conn, run)
            missing = [e for e in lines if e.get("category") == "not_in_books"
                       and e.get("chunk_id") and not _locked(conn, e)
                       and not drafted_for_line(conn, e, a[1], [x for x in lines
                                                                if x.get("category") == "not_in_books"])]
            return (True, "") if missing else (False, "no line of this statement after the period lock is missing "
                                                     "from the books without a drafted entry")
        if name in ("draft_doc", "sketch_doc") and len(a) == 1 and a[0].isdigit():
            row = conn.execute("SELECT status FROM documents WHERE id = ?", (int(a[0]),)).fetchone()
            if row is None:
                return False, "the document is not in this client"
            if row["status"] != "indexed":
                return False, "the document is not searchable yet (Documents → Maintenance)"
            return True, ""
        if name == "reverse" and a and a[0].isdigit():
            from private_ledger.controls.corrections import posted_entry
            entry = posted_entry(conn, int(a[0]))
            if entry is None:
                return False, "the entry is not a posted entry in this client"
            why = _reversal_state(conn, int(a[0]))
            return (False, why) if why else (True, "")
        if name == "anomaly" and a and len(a[0]) == 7:
            return True, ""
        return False, "unknown action"
    finally:
        conn.close()


# ------------------------------------------------------------------ performing (enqueue only)
def perform(services, client_id: str, act: str, proposer: str = "") -> ActionResult:
    """Run one action. Re-checks ``available`` first; every branch only enqueues proposals."""
    ws = services.workspace(client_id)
    ok, why = available(ws, act)
    _, args = nav.parse(act)
    name = args[0] if args else ""
    label = NAMES.get(name, "This action")
    if not ok:
        return ActionResult(False, f"{label}: not done, because {why}.")
    a = args[1:]
    if name == "draft_line":
        conn = ws.connect()
        try:
            e = statement_line(conn, int(a[0]), a[1], a[2])
        finally:
            conn.close()
        line = {"date": e.get("date"), "description": e.get("description", ""), "amount": e.get("amount"),
                "chunk_id": e.get("chunk_id"), "account": a[1], "document": e.get("document", "")}
        r = services.draft_entry(client_id, "", statement_line=line)
        return _from_agent(r, f"statement line {e.get('date')} {e.get('description', '')} {e.get('amount')}")
    if name == "draft_missing":
        conn = ws.connect()
        try:
            run = latest_run_for(conn, int(a[0]), a[1])
            lines = month_end.open_lines(conn, run)
            exceptions = [e for e in lines if not _locked(conn, e)
                          and not drafted_for_line(conn, e, a[1], [x for x in lines
                                                                   if x.get("category") == "not_in_books"])]
        finally:
            conn.close()
        out = services.suggest_exception_entries(client_id, exceptions, a[1])
        ids = list(out.proposal_ids)
        return ActionResult(bool(ids), (f"{len(ids)} entr{'y' if len(ids) == 1 else 'ies'} drafted: proposal "
                                        + ", ".join(f"#{i}" for i in ids) + " added to the Review Queue.") if ids else
                            "No entry could be drafted with confidence; the lines stay open (see the review notes).",
                            ids)
    if name == "sketch_line":
        from private_ledger.agents import alternatives
        conn = ws.connect()
        try:
            e = statement_line(conn, int(a[0]), a[1], a[2])
        finally:
            conn.close()
        out = alternatives.sketch_for_statement_line(ws, e, a[1], services.actor)
        return _from_sketches(out)
    if name == "draft_doc":
        r = services.draft_entry(client_id, "", document_id=int(a[0]))
        return _from_agent(r, "the document")
    if name == "sketch_doc":
        from private_ledger.agents import alternatives
        return _from_sketches(alternatives.sketch_for_document(ws, int(a[0]), services.actor))
    if name == "reverse":
        from private_ledger.controls import corrections
        conn = ws.connect()
        try:
            entry = corrections.posted_entry(conn, int(a[0]))
            reason = "Questioned by a review finding"
            if len(a) > 1 and a[1].isdigit():
                note = conn.execute("SELECT payload FROM proposals WHERE id = ? AND kind = 'review_note'",
                                    (int(a[1]),)).fetchone()
                if note:
                    reason = f"Review note #{a[1]}: {json.loads(note['payload']).get('title', '')}"[:300]
            try:
                pid = corrections.propose_reversal(conn, entry["id"], reversal_date(conn, entry["date"]),
                                                   proposer or services.actor, reason)
            except corrections.CorrectionError as exc:
                return ActionResult(False, f"{label}: not done, because {exc}")
        finally:
            conn.close()
        return ActionResult(True, f"Proposal #{pid} added to the Review Queue: the reversal of journal entry "
                            f"#{entry['id']}. Nothing is posted until a reviewer approves it.", [pid])
    if name == "anomaly":
        start, end = month_end.month_bounds(a[0])
        r = services.review_anomalies(client_id, start, end)
        ids = list(r.proposal_ids)
        return ActionResult(True, (f"Anomaly review of {a[0]}: {len(ids)} new review note(s) added to the Review "
                                   "Queue" + (": " + ", ".join(f"#{i}" for i in ids) if ids else "") + "."), ids)
    if name == "process":
        r = services.process_statement(client_id, int(a[0]), a[1])
        ids = list(r.proposal_ids)
        return ActionResult(r.status == "completed", r.message + (" Proposals: " + ", ".join(f"#{i}" for i in ids)
                                                                  + "." if ids else ""), ids)
    return ActionResult(False, "Unknown action.")


def _from_agent(r, what: str) -> ActionResult:
    ids = list(getattr(r, "proposal_ids", []) or [])
    if r.status == "proposed" and ids:
        return ActionResult(True, f"Proposal {', '.join(f'#{i}' for i in ids)} added to the Review Queue for {what}. "
                            "It was checked against the accounting rules, the cited source and the books; nothing is "
                            "posted until a reviewer approves it.", ids)
    return ActionResult(False, f"No entry was drafted for {what}: {str(r.message).removeprefix('No proposal made: ')}")


def _from_sketches(out) -> ActionResult:
    ids = [s.proposal_id for s in out]
    if not ids:
        return ActionResult(False, "No alternative was drafted: no similar posted entry gives a safe one (it must "
                            "share a distinctive word and pass the evidence and duplicate checks).")
    return ActionResult(True, f"Alternative{'s' if len(ids) > 1 else ''} {', '.join(f'#{i}' for i in ids)} added to "
                        "the Review Queue (approve at most one): " + "; ".join(s.description for s in out) + ".", ids)


# ------------------------------------------------------------------ actions offered on a proposal
def for_proposal(ws, row) -> list[tuple[str, str]]:
    """(label, action target) that are safe now for a pending review note (read-only)."""
    if row["kind"] != "review_note" or row["status"] != "pending":
        return []
    p = json.loads(row["payload"])
    rule = str(p.get("rule", ""))
    docs = [d for d in p.get("document_ids") or [] if isinstance(d, int)]
    out: list[tuple[str, str]] = []
    if rule == "reconciliation:needs_judgment" and docs:
        line_ref = str(p.get("period", "")).partition(" ")[2]
        conn = ws.connect()
        try:
            acct = next((d.get("account") for d in _runs_of(conn, docs[0])), None)
        finally:
            conn.close()
        if acct and line_ref:
            out += [("Draft entry for this line with the AI", target("draft_line", docs[0], acct, line_ref)),
                    ("Draft alternative from history", target("sketch_line", docs[0], acct, line_ref))]
    elif rule in ("document:needs_judgment", "unused_document") and docs:
        out += [("Draft entries from this document", target("draft_doc", docs[0])),
                ("Draft alternative from history", target("sketch_doc", docs[0]))]
    entries = [e for e in p.get("entry_ids") or [] if isinstance(e, int)]
    if rule in ("duplicate_entries", "future_dated") and entries:
        out.append((f"Prepare reversal of journal entry #{entries[-1]}", target("reverse", entries[-1], row["id"])))
    return [(label, t) for label, t in out if available(ws, t)[0]]


def _runs_of(conn, document_id: int) -> list[dict]:
    rows = []
    for r in conn.execute("SELECT details FROM audit_log WHERE action = 'agent.run' AND "
                          "target = 'agent:reconciliation-matcher' ORDER BY seq DESC"):
        d = json.loads(r["details"])
        if d.get("document_id") == int(document_id) and d.get("outcome") == "completed":
            rows.append(d)
    return rows

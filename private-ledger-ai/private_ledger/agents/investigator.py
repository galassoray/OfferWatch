"""Account discrepancy investigation: point at a difference, get a cited, ranked explanation.

Deterministic and read-only. No language model is involved, so no figure can be invented: every
amount in a report is a posted balance, a posted entry, a pending proposal, or a value recorded by
a reconciliation run (statement closing balance, statement lines, outstanding items), and every
one of them is cited. When something cannot be read (a statement that is not searchable, a
reconciliation that was never run, a line that is not in the latest run), the report says so and
does not fill the gap.

What it looks at, for one account of the current client and one date range:

* the books        - opening and closing balance, the posted entries in the range, pending drafts;
* the outside      - the latest reconciliation of a bank statement covering the range (statement
                     closing balance, lines missing from the books with the matcher's diagnosis,
                     items in the books not yet on the statement), or "no external source";
* the difference   - books minus statement at the statement's end date, what timing items and
                     open statement lines account for, and what remains unexplained;
* likely causes    - ranked high / medium / low, each with the records involved and whether a fix
                     is already waiting, can be queued in one click, or needs a person.

It writes nothing except, optionally, ONE review note for the Review Queue (through
``proposals.submit_review_note``), which is not raised again while the same finding on the same
records is waiting or was acknowledged. One-click fixes are only *offered*; they run through
``actions.perform``, which enqueues and re-checks safety (including the period lock) at click time.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, timedelta

from private_ledger import actions
from private_ledger import navigation as nav
from private_ledger.agents import month_end, runctx
from private_ledger.agents.proposals import submit_review_note
from private_ledger.controls import audit, history
from private_ledger.controls.corrections import reversal_links
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.reconciliation import account_balance_cents, parse_signed_cents, statement_line_status
from private_ledger.controls.review_notes import fingerprint, raised_findings
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace

AGENT_NAME = "investigator"
HIGH, MEDIUM, LOW = "high", "medium", "low"
RANK = {HIGH: 0, MEDIUM: 1, LOW: 2}
STALE_OUTSTANDING_DAYS = 30
MAX_ENTRIES_SHOWN = 15


class InvestigationError(ValueError):
    """The investigation cannot start (unknown account, bad dates): nothing was read or written."""


# ------------------------------------------------------------------ report structure
@dataclass
class Ref:
    """A cited record: ``target`` is a navigation target (``entry:7``, ``proposal:12``, ``document:1``...)."""
    target: str
    label: str
    detail: str = ""


@dataclass
class Fix:
    kind: str                   # existing | action | manual | none
    text: str
    target: str = ""            # proposal:N for existing, act:... for action


@dataclass
class Cause:
    key: str
    title: str
    confidence: str
    why: str
    refs: list[Ref] = field(default_factory=list)
    fix: Fix = field(default_factory=lambda: Fix("none", ""))
    effect_cents: int | None = None     # its share of (books - statement), when it has one
    focus: bool = False                 # about the exact line / amount the investigation was opened for


@dataclass
class Step:
    kind: str                   # action | existing | manual | none
    text: str
    target: str = ""

    @property
    def drafts_entry(self) -> bool:
        """The step is a one-click draft of one specific entry by the journal drafter."""
        return self.kind == "action" and self.target.startswith("act:draft_line:")


@dataclass
class Investigation:
    account: str
    account_name: str
    account_type: str
    start: str
    end: str
    lock: str | None = None
    focus_amount_cents: int | None = None
    focus_line: dict | None = None
    # the books
    opening_cents: int = 0
    debits_cents: int = 0
    credits_cents: int = 0
    closing_cents: int = 0
    entries: list[dict] = field(default_factory=list)          # {"id","date","memo","effect_cents"}
    entry_count: int = 0
    pending: list[dict] = field(default_factory=list)          # {"id","date","memo","effect_cents"}
    # the outside
    source: str = "none"                                       # statement | none
    document_id: int | None = None
    document_name: str = ""
    statement_start: str = ""
    statement_end: str = ""
    statement_closing_cents: int | None = None
    books_at_statement_end_cents: int | None = None
    reconciled_at: str = ""
    complete_verified: bool = False
    stale: bool = False
    outstanding: list[dict] = field(default_factory=list)      # {"entry_id","date","memo","amount_cents"}
    open_lines: list[dict] = field(default_factory=list)       # exception rows still open
    # the difference
    difference_cents: int | None = None
    difference_label: str = ""
    timing_cents: int = 0
    unrecorded_cents: int = 0
    unexplained_cents: int | None = None
    # conclusions
    causes: list[Cause] = field(default_factory=list)
    recommended: Step = field(default_factory=lambda: Step("none", ""))
    gaps: list[str] = field(default_factory=list)              # what could not be read or verified
    citations: list[Ref] = field(default_factory=list)
    headline: str = ""
    note_id: int | None = None
    note_status: str = ""                                      # new | pending | approved | ""

    @property
    def needs_attention(self) -> bool:
        """Worth a review note: a medium/high finding with something to do, or an amount nothing explains.
        Low-confidence hints alone (an item in transit, a missing statement) are shown but not queued."""
        return any(c.confidence != LOW and c.fix.kind != "none" for c in self.causes) or \
            bool(self.unexplained_cents) or (self.source != "statement" and bool(self.difference_cents))


def money(cents: int | None) -> str:
    if cents is None:
        return "n/a"
    return ("-" if cents < 0 else "") + f"{abs(cents) / 100:,.2f}"


# ------------------------------------------------------------------ entry point
def investigate(ws: Workspace, account: str, start: str | None = None, end: str | None = None, *,
                amount: str | int | None = None, document_id: int | None = None, line_ref: str | None = None,
                actor: str = "", record: bool = True) -> Investigation:
    """Investigate ``account`` of THIS client over ``start``..``end`` (read-only).

    ``amount``: a specific difference to explain (text like '-25.00' or cents). ``document_id`` and
    ``line_ref``: a specific statement line. With ``record`` the conclusion is queued as one review
    note (or the existing one is reported) and the run is written to the audit trail.
    """
    conn = ws.connect()
    try:
        inv = _gather(ws, conn, account, start, end, amount, document_id, line_ref)
    finally:
        conn.close()
    if record:
        _record(ws, actor or "investigator", inv)
    return inv


def _gather(ws, conn, account, start, end, amount, document_id, line_ref) -> Investigation:
    account = str(account or "").strip()
    row = conn.execute("SELECT code, name, type FROM accounts WHERE code = ?", (account,)).fetchone()
    if row is None:
        raise InvestigationError(f"Account {account or '(none)'} is not in this client's chart of accounts.")
    focus_amount = None
    if amount not in (None, ""):
        focus_amount = amount if isinstance(amount, int) else parse_signed_cents(str(amount))
        if focus_amount is None:
            raise InvestigationError(f"'{amount}' is not an amount (use a form like 1,250.00 or -25.00).")
    for d in (start, end):
        if d:
            try:
                date.fromisoformat(d)
            except ValueError:
                raise InvestigationError(f"'{d}' is not a date (use YYYY-MM-DD).") from None

    gaps: list[str] = []
    run = _choose_run(conn, account, start, end, document_id, gaps)
    if not (start and end):
        if run and run.get("period_start") and run.get("period_end"):
            start, end = start or run["period_start"], end or run["period_end"]
        else:
            last = max((e.date for e in history.posted_entries(conn) if account in e.accounts), default=None)
            month = (last or date.today().isoformat())[:7]
            m_start, m_end = month_end.month_bounds(month)
            start, end = start or m_start, end or m_end
    if start > end:
        raise InvestigationError(f"The start date {start} is after the end date {end}.")

    inv = Investigation(row["code"], row["name"], row["type"], start, end, get_period_lock(conn), focus_amount)
    inv.gaps = gaps
    _books(conn, inv)
    if run:
        _outside(conn, inv, run)
    else:
        inv.difference_label = _no_source_label(inv)
    if document_id is not None and line_ref:
        _focus_line(conn, inv, run, int(document_id), str(line_ref))
    _difference(inv)
    _causes(ws, conn, inv)
    _recommend(ws, inv)
    _cite(inv)
    inv.headline = _headline(inv)
    return inv


# ------------------------------------------------------------------ the books
def _effect(e: history.PastEntry, account: str) -> int:
    return sum(d - c for a, d, c in e.lines if a == account)


def _books(conn, inv: Investigation) -> None:
    act = history.account_activity(conn, inv.account, inv.start, inv.end)
    inv.opening_cents, inv.debits_cents, inv.credits_cents = act["opening"], act["debits"], act["credits"]
    inv.closing_cents = act["opening"] + act["debits"] - act["credits"]
    mine = [e for e in history.posted_entries(conn, inv.start, inv.end) if inv.account in e.accounts]
    inv.entry_count = len(mine)
    inv.entries = [{"id": e.ref, "date": e.date, "memo": e.memo, "effect_cents": _effect(e, inv.account),
                    "lines": e.lines} for e in mine]
    inv.pending = [{"id": p.ref, "date": p.date, "memo": p.memo, "effect_cents": _effect(p, inv.account)}
                   for p in history.pending_journal_proposals(conn)
                   if inv.account in p.accounts and (not p.date or inv.start <= p.date <= inv.end)]


# ------------------------------------------------------------------ the outside source
def _choose_run(conn, account, start, end, document_id, gaps) -> dict | None:
    if document_id is not None:
        doc = conn.execute("SELECT id, original_name, status FROM documents WHERE id = ?", (int(document_id),)).fetchone()
        if doc is None:
            gaps.append(f"Document #{document_id} is not in this client, so nothing from it is used.")
            return None
        run = actions.latest_run_for(conn, int(document_id), account)
        if run is None:
            gaps.append(f"'{doc['original_name']}' has not been reconciled against account {account}: there are no "
                        "statement figures to compare with until it is (Bank Reconciliation).")
        return run
    if start and end:
        return month_end.latest_reconciliations(conn, start, end).get(account)
    best = None
    for r in conn.execute("SELECT ts, details FROM audit_log WHERE action = 'agent.run' AND "
                          "target = 'agent:reconciliation-matcher' ORDER BY seq"):
        d = json.loads(r["details"])
        if d.get("outcome") == "completed" and d.get("account") == account:
            best = {**d, "_ts": r["ts"]}
    return best


def _outside(conn, inv: Investigation, run: dict) -> None:
    inv.source = "statement"
    inv.document_id = run.get("document_id")
    doc = conn.execute("SELECT original_name, status FROM documents WHERE id = ?", (inv.document_id,)).fetchone() \
        if inv.document_id is not None else None
    inv.document_name = doc["original_name"] if doc else (run.get("source_labels") or [""])[0]
    if doc is not None and doc["status"] != "indexed":
        inv.gaps.append(f"'{inv.document_name}' is not searchable now (status: {doc['status']}). Its figures below "
                        "are the ones recorded when it was reconciled; they could not be re-read.")
    inv.statement_start, inv.statement_end = run.get("period_start") or "", run.get("period_end") or ""
    inv.reconciled_at = str(run.get("_ts") or "")
    inv.complete_verified = bool(run.get("complete_verified"))
    inv.statement_closing_cents = run.get("statement_closing_cents")
    if inv.statement_closing_cents is None:
        inv.gaps.append(f"The closing balance of '{inv.document_name}' could not be read, so the books cannot be "
                        "compared with it as a whole; individual statement lines are still explained.")
    if not inv.complete_verified:
        inv.gaps.append(f"'{inv.document_name}' was not verified complete (opening balance + transactions = closing "
                        "balance), so lines may be missing from what was read. "
                        + str(run.get("completeness") or ""))
    if inv.statement_end:
        inv.books_at_statement_end_cents = account_balance_cents(conn, inv.account, inv.statement_end)
    posted = history.last_posted_at(conn, inv.account)
    inv.stale = bool(posted) and posted > inv.reconciled_at
    if inv.stale:
        inv.gaps.append(f"Entries were posted to account {inv.account} after the statement was reconciled "
                        f"({inv.reconciled_at[:16].replace('T', ' ')}), so the statement figures below are out of date.")
    for o in run.get("outstanding") or []:
        cents = parse_signed_cents(str(o.get("amount", "")).replace(" ", ""))
        if cents is None:
            continue
        inv.outstanding.append({"entry_id": o.get("journal_entry_id") or o.get("entry_id"), "date": o.get("date", ""),
                                "memo": o.get("memo") or o.get("description", ""), "amount_cents": cents})
    for e in month_end.open_lines(conn, run):
        cents = parse_signed_cents(str(e.get("amount", "")).replace(" ", ""))
        if cents is None:
            inv.gaps.append(f"Statement line {e.get('line_ref')} ('{e.get('description', '')}') has no readable "
                            "amount; it is not used.")
            continue
        inv.open_lines.append({**e, "document_id": e.get("document_id") or inv.document_id, "amount_cents": cents})
    for e in run.get("exceptions") or []:
        if e.get("category") == "unverifiable" or str(e.get("reason", "")).startswith("not verifiable"):
            inv.gaps.append(f"Statement line {e.get('line_ref')} ({e.get('date', '')} '{e.get('description', '')}') "
                            "was read but its amount is not written in the cited statement text, so it is not used.")


def _focus_line(conn, inv: Investigation, run: dict | None, document_id: int, line_ref: str) -> None:
    if run is None or run.get("document_id") != document_id:
        if not any(f"#{document_id}" in g or "not been reconciled" in g for g in inv.gaps):
            inv.gaps.append(f"Statement line {line_ref} of document #{document_id} is not in the reconciliation used "
                            "here, so it cannot be explained from recorded figures.")
        return
    status = statement_line_status(conn, document_id).get(line_ref)
    hit = next((e for e in inv.open_lines if str(e.get("line_ref")) == line_ref), None)
    if hit is not None:
        inv.focus_line = hit
        return
    raw = next((e for e in run.get("exceptions") or [] if str(e.get("line_ref")) == line_ref), None)
    if status is not None:
        inv.focus_line = {**(raw or {}), "line_ref": line_ref, "resolved": status}
        return
    inv.gaps.append(f"Statement line {line_ref} is not among the open lines of the latest reconciliation of "
                    f"'{inv.document_name}'. Process the statement again if it changed.")


# ------------------------------------------------------------------ the difference
def _no_source_label(inv: Investigation) -> str:
    if month_end.SUSPENSE.search(inv.account_name or ""):
        return "a holding (suspense) account: it should be zero once everything in it is classified"
    if inv.account_type == "asset" and month_end.CASHY.search(inv.account_name or ""):
        return "no bank statement for this period has been reconciled, so there is no external figure"
    return "no external source: this account is not reconciled to a statement, so the books are the only record"


def _difference(inv: Investigation) -> None:
    if inv.source == "statement" and inv.statement_closing_cents is not None \
            and inv.books_at_statement_end_cents is not None:
        inv.difference_cents = inv.books_at_statement_end_cents - inv.statement_closing_cents
        inv.timing_cents = sum(o["amount_cents"] for o in inv.outstanding)
        inv.unrecorded_cents = sum(e["amount_cents"] for e in inv.open_lines)
        # books - statement = items in the books not yet on the statement - lines not yet in the books + remainder
        inv.unexplained_cents = None if inv.stale else (inv.difference_cents - inv.timing_cents
                                                        + inv.unrecorded_cents)
        inv.difference_label = f"books minus statement at {inv.statement_end}"
        return
    if inv.focus_amount_cents is not None:
        inv.difference_cents = inv.focus_amount_cents
        inv.difference_label = "the amount you asked about"
        return
    if month_end.SUSPENSE.search(inv.account_name or "") and inv.closing_cents:
        inv.difference_cents = inv.closing_cents
        inv.difference_label = f"balance left in a holding account at {inv.end} (should be zero)"
    elif inv.account_type == "asset" and month_end.CASHY.search(inv.account_name or "") and inv.closing_cents < 0:
        inv.difference_cents = inv.closing_cents
        inv.difference_label = f"cash balance below zero at {inv.end}"


# ------------------------------------------------------------------ causes
def _entry_ref(e: dict | history.PastEntry, conn=None) -> Ref:
    if isinstance(e, history.PastEntry):
        return Ref(nav.entry(e.ref), f"journal entry #{e.ref}", f"{e.date} '{e.memo}'")
    return Ref(nav.entry(e["id"]), f"journal entry #{e['id']}", f"{e['date']} '{e['memo']}'")


def _line_ref(inv: Investigation, line: dict) -> Ref:
    doc = line.get("document_id") or inv.document_id
    where = f"{line.get('document') or inv.document_name}, {line.get('locator') or line.get('line_ref')}"
    return Ref(nav.recon(doc, inv.account) if doc else nav.screen("recon"),
               f"statement line {line.get('line_ref')}",
               f"{line.get('date', '')} '{line.get('description', '')}' {money(line.get('amount_cents'))} ({where})")


def _reversal_fix(conn, entry_id: int, note: str) -> Fix:
    for link in reversal_links(conn).get(int(entry_id), []):
        if link["status"] == "pending":
            return Fix("existing", f"A reversal of journal entry #{entry_id} is already waiting as proposal "
                       f"#{link['proposal_id']}: review and approve it.", nav.proposal(link["proposal_id"]))
        return Fix("none", f"Journal entry #{entry_id} was already reversed by journal entry "
                   f"#{link['journal_entry_id']}; nothing more to queue.")
    return Fix("action", note, actions.target("reverse", entry_id))


def _lock_text(inv: Investigation, day: str) -> str:
    return (f"It is dated {day}, inside the locked period (locked through {inv.lock}). The app will not propose an "
            "entry there. Either record it in the first open period with a memo citing the statement line, or "
            "have whoever controls the lock reopen the period first; that is a judgment for the reviewer.")


def _causes(ws, conn, inv: Investigation) -> None:
    out: list[Cause] = []
    focus_ref = str((inv.focus_line or {}).get("line_ref") or "")
    if inv.focus_line and inv.focus_line.get("resolved"):
        st = inv.focus_line["resolved"]
        out.append(Cause("line_resolved", f"Statement line {focus_ref} is already {st['status']}", HIGH,
                         f"Since the reconciliation, this line was {st['status']}"
                         + (f" (proposal #{st['proposal_id']})" if st.get("proposal_id") else "")
                         + ". Nothing is left to explain for it.",
                         [Ref(nav.proposal(st["proposal_id"]), f"proposal #{st['proposal_id']}", st["status"])]
                         if st.get("proposal_id") else [],
                         Fix("none", "No action needed for this line."), focus=True))
    consumed: set[str] = set()                  # statement lines already explained by a duplicate
    dupes = _outstanding_causes(conn, inv, consumed)
    for line in inv.open_lines:
        if str(line.get("line_ref")) in consumed:
            continue
        c = _line_cause(ws, conn, inv, line, actions.drafted_for_line(conn, line, inv.account))
        if c:
            c.focus = bool(focus_ref) and str(line.get("line_ref")) == focus_ref
            out.append(c)
    for c in dupes:
        c.focus = c.focus or bool(focus_ref and any(r.label == f"statement line {focus_ref}" for r in c.refs))
    out += dupes
    if inv.source != "statement":
        out += _duplicate_causes(conn, inv, skip=set())
    out += _suspense_causes(conn, inv)
    out += _amount_causes(conn, inv, out)
    out += _pending_causes(inv, out)
    if inv.stale and inv.document_id:
        act = actions.target("process", inv.document_id, inv.account)
        ok, _ = _available(ws, act)
        out.append(Cause("stale", "The reconciliation is out of date", MEDIUM,
                         f"Entries were posted to account {inv.account} after '{inv.document_name}' was reconciled, "
                         "so its comparison does not include them. Re-run it before relying on the difference.",
                         [Ref(nav.recon(inv.document_id, inv.account), f"reconciliation of {inv.document_name}",
                              inv.reconciled_at[:16].replace("T", " "))],
                         Fix("action", "Process the statement again (queues match proposals only).", act) if ok
                         else Fix("manual", "Reconcile the statement again in Bank Reconciliation.")))
    if inv.source == "none" and inv.account_type == "asset" and month_end.CASHY.search(inv.account_name or "") \
            and inv.entry_count:
        out.append(Cause("no_statement", "No bank statement to compare with", LOW,
                         f"No reconciliation of account {inv.account} covers {inv.start} to {inv.end}. Without the "
                         "bank's figures, missing or duplicated items cannot be confirmed.", [],
                         Fix("manual", "Upload the bank statement for this period and process it (Bank "
                             "Reconciliation).")))
    for c in out:
        if inv.focus_amount_cents is not None and c.effect_cents is not None and \
                abs(c.effect_cents) == abs(inv.focus_amount_cents):
            c.focus = True
    out.sort(key=lambda c: (not c.focus, RANK[c.confidence], c.fix.kind in ("none",),
                            -abs(c.effect_cents or 0)))
    inv.causes = out


def _available(ws: Workspace, act: str) -> tuple[bool, str]:
    return actions.available(ws, act)


def _line_cause(ws, conn, inv: Investigation, line: dict, drafted: int | None) -> Cause | None:
    cat = line.get("category") or ""
    amt = line["amount_cents"]
    ref = _line_ref(inv, line)
    related = line.get("related_entry_id")
    rel_refs = [Ref(nav.entry(related), f"journal entry #{related}", "")] if related else []
    day = str(line.get("date") or "")
    explanation = str(line.get("explanation") or line.get("reason") or "").strip()
    locked = bool(inv.lock and day and day <= inv.lock)
    if cat == "not_in_books":
        conf = HIGH if (line.get("chunk_id") and inv.complete_verified) else MEDIUM
        why = (f"The statement shows {money(amt)} on {day} ('{line.get('description', '')}') and no posted entry on "
               f"account {inv.account} has that amount and direction near that date. It looks like "
               f"{line.get('hint') or 'an unrecorded transaction'}.")
        if drafted:
            fix = Fix("existing", history.already_waiting_message([drafted]) + ". Review it in the Review Queue "
                      "instead of drafting the line again.", nav.proposal(drafted))
            rel_refs = [Ref(nav.proposal(drafted), f"proposal #{drafted}", "drafted entry, waiting for review")]
        elif locked:
            fix = Fix("manual", _lock_text(inv, day))
        else:
            act = actions.target("draft_line", line.get("document_id") or inv.document_id, inv.account,
                                 line.get("line_ref"))
            ok, why_not = _available(ws, act)
            fix = (Fix("action", "Draft the entry for this line (same amount, direction and date; it cites the "
                       "statement line and goes to the Review Queue).", act) if ok
                   else Fix("manual", f"Record it by hand (Journal → Enter an entry): one click is not possible "
                            f"because {why_not}."))
        return Cause("missing_line", f"Missing from the books: {line.get('description', '')} {money(amt)}", conf,
                     why, [ref, *rel_refs], fix, -amt)
    if cat == "booked_backwards" and related:
        fix = _reversal_fix(conn, related, f"Step 1 of 2: prepare the reversal of journal entry #{related}"
                            + (f" (dated after the lock, {actions.reversal_date(conn, day)})" if locked else "")
                            + ". Once it is approved, investigate again: the line will then be offered for drafting "
                              "on the correct side.")
        return Cause("booked_backwards", f"Booked on the wrong side: journal entry #{related}", HIGH,
                     explanation or f"Journal entry #{related} has {money(abs(amt))} on the opposite side.",
                     [ref, *rel_refs], fix, -2 * amt)
    if cat == "transposed_digits" and related:
        return Cause("transposed", f"Digits possibly transposed in journal entry #{related}", MEDIUM, explanation,
                     [ref, *rel_refs], Fix("manual", f"Compare journal entry #{related} with its source document. If "
                                           f"the statement amount is right, reverse #{related} and enter the correct "
                                           "amount; if the entry is right, ask the bank."))
    if cat == "other_account" and related:
        return Cause("other_account", f"Recorded through another account: journal entry #{related}", MEDIUM,
                     explanation, [ref, *rel_refs],
                     Fix("manual", f"Check which bank account actually paid. If it was {inv.account}, correct journal "
                         f"entry #{related} (reverse it and re-enter it on {inv.account}) instead of booking it twice."))
    if cat == "possible_duplicate":
        return Cause("bank_duplicate", f"The bank may have charged this twice: {money(amt)}", MEDIUM, explanation,
                     [ref, *rel_refs], Fix("manual", "Check the statement and ask the bank whether the charge was "
                                           "duplicated before booking anything; do not record it twice."))
    if cat == "timing":
        return Cause("timing_line", f"Timing difference: {line.get('description', '')} {money(amt)}", LOW,
                     explanation, [ref, *rel_refs],
                     Fix("manual", f"No new entry is needed. Check the date of journal entry #{related}; match the "
                         "line by hand in Bank Reconciliation if it is the same transaction.") if related
                     else Fix("none", "No new entry is needed."))
    if cat == "ambiguous":
        return Cause("ambiguous", f"More than one entry fits: {line.get('description', '')} {money(amt)}", MEDIUM,
                     explanation or "Several posted entries fit this line equally well.", [ref],
                     Fix("manual", "Match it by hand in Bank Reconciliation: only a person can tell which entry it "
                         "is."))
    return Cause("open_line", f"Open statement line: {line.get('description', '')} {money(amt)}", LOW,
                 explanation or "The line is open; the matcher gave no diagnosis.", [ref, *rel_refs],
                 Fix("manual", "Review it in Bank Reconciliation."), -amt)


def _same_lines(a: list, b: list) -> bool:
    return sorted(a) == sorted(b)


def _gap(a: str, b: str) -> int:
    try:
        return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)
    except ValueError:
        return 9999


def _outstanding_causes(conn, inv: Investigation, consumed: set[str]) -> list[Cause]:
    out = []
    pairs = history.reversal_pairs(conn)
    reversed_ids = {e for p in pairs for e in p}
    window = history.posted_entries(conn, (date.fromisoformat(inv.statement_start or inv.start) - timedelta(days=10))
                                    .isoformat(), inv.statement_end or inv.end) if inv.outstanding else []
    by_id = {e.ref: e for e in window}
    outstanding_ids = {o["entry_id"] for o in inv.outstanding}
    for o in inv.outstanding:
        e = by_id.get(o["entry_id"])
        twin = None
        if e is not None and e.ref not in reversed_ids:
            twins = [x for x in window if x.ref != e.ref and x.ref not in reversed_ids and _same_lines(x.lines, e.lines)
                     and _gap(x.date, e.date) <= 3]
            twins.sort(key=lambda x: (x.ref in outstanding_ids, x.ref))
            twin = twins[0] if twins else None
        if twin is not None:
            cleared = twin.ref not in outstanding_ids
            exact = twin.date == e.date and (twin.memo or "").strip().lower() == (e.memo or "").strip().lower()
            copy = e if cleared else max(e, twin, key=lambda x: x.ref)
            if not cleared and copy.ref != e.ref:
                continue                       # reported once, from the later copy
            other = twin if copy is e else e
            # Neither matched, but the statement shows ONE line that both fit (the matcher could not choose).
            single = None if cleared else next(
                (ln for ln in inv.open_lines if ln.get("category") == "ambiguous"
                 and ln["amount_cents"] == _effect(copy, inv.account) and _gap(str(ln.get("date")), copy.date) <= 10
                 and str(ln.get("line_ref")) not in consumed), None)
            conf = HIGH if (cleared or single or exact) else MEDIUM
            if single:
                consumed.add(str(single.get("line_ref")))
                why = (f"The statement shows this {money(abs(single['amount_cents']))} only once ({single.get('date')}, "
                       f"'{single.get('description', '')}'), but the books have it twice: journal entries #{other.ref} "
                       f"({other.date}, '{other.memo}') and #{copy.ref} ({copy.date}, '{copy.memo}') have exactly the "
                       "same lines. That is why the line could not be matched. After the copy is reversed, the line "
                       f"matches #{other.ref}.")
            else:
                why = (f"Journal entry #{copy.ref} ({copy.date}, '{copy.memo}') has exactly the same lines as journal "
                       f"entry #{other.ref} ({other.date})"
                       + (", which the bank statement shows, while #{} is not on the statement.".format(copy.ref)
                          if cleared else ", and neither is on the statement yet: both may be real, or one is a copy.")
                       + " A payment recorded twice looks exactly like this.")
            which = ("the copy not on the statement" if cleared else
                     f"the later copy (the statement line then matches #{other.ref})" if single else "the later copy")
            fix = _reversal_fix(conn, copy.ref, f"Prepare the reversal of journal entry #{copy.ref}, {which}"
                                + (f", dated after the lock ({actions.reversal_date(conn, copy.date)})"
                                   if inv.lock and copy.date <= inv.lock else "")
                                + ". Check the source document first if both could be real.")
            out.append(Cause("duplicate_entry", f"Recorded twice: journal entry #{copy.ref} duplicates #{other.ref}",
                             conf, why, [_entry_ref(copy), _entry_ref(other)]
                             + ([_line_ref(inv, single)] if single else []), fix, o["amount_cents"]))
            continue
        age = _gap(o["date"], inv.statement_end or inv.end)
        ref = Ref(nav.entry(o["entry_id"]), f"journal entry #{o['entry_id']}", f"{o['date']} '{o['memo']}'") \
            if o.get("entry_id") else Ref(nav.account(inv.account), "outstanding item", f"{o['date']} '{o['memo']}'")
        if age > STALE_OUTSTANDING_DAYS:
            out.append(Cause("stale_outstanding", f"Old item not on the statement: {o['memo']} {money(o['amount_cents'])}",
                             MEDIUM, f"Journal entry #{o['entry_id']} is dated {o['date']}, {age} days before the "
                             "statement ends, and still has not cleared the bank. It may be lost, voided or "
                             "recorded in error.", [ref],
                             Fix("manual", "Confirm with the client whether it was voided or reissued; if it will "
                                 "never clear, reverse it (after approval it leaves the books)."), o["amount_cents"]))
        else:
            out.append(Cause("timing", f"Not yet on the statement: {o['memo']} {money(o['amount_cents'])}", LOW,
                             f"Journal entry #{o['entry_id']} ({o['date']}) is in the books but not on the statement "
                             "yet: an item in transit. It should clear on the next statement; no entry is needed.",
                             [ref], Fix("none", "No action: check it clears on the next statement."),
                             o["amount_cents"]))
    return out


def _duplicate_causes(conn, inv: Investigation, skip: set) -> list[Cause]:
    pairs = history.reversal_pairs(conn)
    reversed_ids = {e for p in pairs for e in p}
    entries = [e for e in history.posted_entries(conn, inv.start, inv.end) if inv.account in e.accounts
               and e.ref not in reversed_ids]
    out = []
    for i, a in enumerate(entries):
        for b in entries[i + 1:]:
            if b.ref in skip or not _same_lines(a.lines, b.lines) or _gap(a.date, b.date) > 3:
                continue
            skip.add(b.ref)
            exact = a.date == b.date and (a.memo or "").strip().lower() == (b.memo or "").strip().lower()
            fix = _reversal_fix(conn, b.ref, f"Prepare the reversal of journal entry #{b.ref}, the later copy"
                                + (f" (dated after the lock, {actions.reversal_date(conn, b.date)})"
                                   if inv.lock and b.date <= inv.lock else "")
                                + ". Check the source documents first if both could be real.")
            out.append(Cause("duplicate_entry", f"Recorded twice: journal entry #{b.ref} duplicates #{a.ref}",
                             HIGH if exact else MEDIUM,
                             f"Journal entries #{a.ref} ({a.date}, '{a.memo}') and #{b.ref} ({b.date}, '{b.memo}') "
                             f"have exactly the same lines ({money(a.total_cents)})"
                             + (" on the same date with the same memo." if exact else f", {_gap(a.date, b.date)} "
                                "day(s) apart.") + " No external source confirms which is real.",
                             [_entry_ref(b), _entry_ref(a)], fix, _effect(b, inv.account)))
    return out


def _suspense_causes(conn, inv: Investigation) -> list[Cause]:
    if not month_end.SUSPENSE.search(inv.account_name or ""):
        return []
    names = {r["code"]: r["name"] for r in conn.execute("SELECT code, name FROM accounts")}
    out = []
    for e in sorted(inv.entries, key=lambda x: -abs(x["effect_cents"]))[:5]:
        if not e["effect_cents"]:
            continue
        usual: dict[str, int] = {}
        for s in history.similar_entries(conn, e["memo"], limit=8):
            if s.ref == e["id"] or inv.account in s.accounts:
                continue
            side = [a for a, d, c in s.lines if (d if e["effect_cents"] > 0 else c)
                    and not month_end.SUSPENSE.search(names.get(a, ""))]
            for a in side:
                usual[a] = usual.get(a, 0) + 1
        best = max(usual.items(), key=lambda kv: kv[1]) if usual else None
        why = (f"Journal entry #{e['id']} ({e['date']}, '{e['memo']}') put {money(e['effect_cents'])} into "
               f"{inv.account} {inv.account_name}, a holding account.")
        if best:
            why += (f" Past entries with similar wording used account {best[0]} {names.get(best[0], '')} "
                    f"({best[1]} time{'s' if best[1] > 1 else ''}).")
            text = (f"Reclassify after checking the source: an entry moving {money(abs(e['effect_cents']))} from "
                    f"{inv.account} to {best[0]} {names.get(best[0], '')}"
                    + (f", dated after the lock ({inv.lock})" if inv.lock and e["date"] <= inv.lock else "") + ".")
        else:
            why += " No similar past entry shows where it usually belongs."
            text = "Find the source document and decide the right account, then enter a reclassification."
        out.append(Cause("suspense", f"Unclassified: journal entry #{e['id']} {money(e['effect_cents'])}", MEDIUM, why,
                         [Ref(nav.entry(e["id"]), f"journal entry #{e['id']}", f"{e['date']} '{e['memo']}'")]
                         + ([Ref(nav.account(best[0]), f"account {best[0]}", names.get(best[0], ""))] if best else []),
                         Fix("manual", text), e["effect_cents"]))
    return out


def _swaps(cents: int) -> set[int]:
    s = str(abs(cents))
    out = set()
    for i in range(len(s) - 1):
        if s[i] != s[i + 1]:
            t = s[:i] + s[i + 1] + s[i] + s[i + 2:]
            out.add(int(t))
    return out


def _amount_causes(conn, inv: Investigation, found: list[Cause]) -> list[Cause]:
    """Causes for a specific amount: the remainder nothing else explains, or the amount asked about."""
    targets = []
    if inv.unexplained_cents:
        targets.append(("remainder", inv.unexplained_cents))
    if inv.focus_amount_cents and not (inv.source == "statement" and inv.unexplained_cents == inv.focus_amount_cents):
        targets.append(("asked", inv.focus_amount_cents))
    cited = {r.target for c in found for r in c.refs}
    out = []
    for what, amt in targets:
        a = abs(amt)
        label = "the unexplained remainder" if what == "remainder" else "the amount asked about"
        for e in inv.entries:
            eff = abs(e["effect_cents"])
            t = nav.entry(e["id"])
            if not eff or t in cited:
                continue
            if eff * 2 == a:
                cited.add(t)
                out.append(Cause("wrong_side", f"Possibly on the wrong side: journal entry #{e['id']}", MEDIUM,
                                 f"{label.capitalize()} ({money(amt)}) is exactly twice journal entry #{e['id']} "
                                 f"({e['date']}, '{e['memo']}', {money(e['effect_cents'])} on {inv.account}). An "
                                 "entry booked on the wrong side moves the balance by twice its amount.",
                                 [_entry_ref(e)], Fix("manual", f"Compare journal entry #{e['id']} with its source. If "
                                                      f"it is backwards, reverse it and enter it again on the right "
                                                      "side."), amt))
            elif eff == a and what == "asked":
                cited.add(t)
                out.append(Cause("same_amount", f"Same amount: journal entry #{e['id']}", LOW,
                                 f"Journal entry #{e['id']} ({e['date']}, '{e['memo']}') moved {inv.account} by "
                                 f"{money(e['effect_cents'])}, exactly {label}. If it should not be here (recorded "
                                 "twice, or on the wrong account), that is the difference.", [_entry_ref(e)],
                                 Fix("manual", f"Check journal entry #{e['id']} against its source document."), amt))
            elif a % 9 == 0 and any(abs(eff - s) == a for s in _swaps(eff)):
                cited.add(t)
                meant = next(s for s in _swaps(eff) if abs(eff - s) == a)
                out.append(Cause("transposed", f"Digits possibly transposed: journal entry #{e['id']}", LOW,
                                 f"{label.capitalize()} ({money(amt)}) is divisible by 9, and journal entry #{e['id']} "
                                 f"({money(eff)}) becomes {money(meant)} with two neighboring digits swapped: the "
                                 "classic sign of a transposition.", [_entry_ref(e)],
                                 Fix("manual", f"Compare journal entry #{e['id']} with its source document; if the "
                                     "amount is wrong, reverse it and enter the correct amount."), amt))
        if inv.source != "statement" and what == "asked":
            dups = _duplicate_causes(conn, inv, skip=set())
            for d in dups:
                if abs(d.effect_cents or 0) == a and not any(r.target in cited for r in d.refs[:1]):
                    d.focus = True
                    out.append(d)
    return out


def _pending_causes(inv: Investigation, found: list[Cause]) -> list[Cause]:
    cited = {r.target for c in found for r in c.refs}
    out = []
    goal = inv.unexplained_cents or (inv.focus_amount_cents if inv.source != "statement" else None)
    for p in inv.pending:
        if nav.proposal(p["id"]) in cited or not p["effect_cents"]:
            continue
        closes = goal is not None and p["effect_cents"] == -goal
        out.append(Cause("pending", f"Waiting for review: proposal #{p['id']} {money(p['effect_cents'])}",
                         MEDIUM if closes else LOW,
                         f"Proposal #{p['id']} ({p['date']}, '{p['memo']}') would change {inv.account} by "
                         f"{money(p['effect_cents'])} once approved; it is not in any balance yet."
                         + (" That is exactly the opposite of the difference: approving it would close it, if it is "
                            "right." if closes else ""),
                         [Ref(nav.proposal(p["id"]), f"proposal #{p['id']}", f"{p['date']} '{p['memo']}'")],
                         Fix("existing", f"Review proposal #{p['id']} in the Review Queue.", nav.proposal(p["id"]))))
    return out


# ------------------------------------------------------------------ recommendation
def _recommend(ws, inv: Investigation) -> None:
    for c in inv.causes:
        if c.confidence != HIGH:
            continue
        if c.fix.kind == "action":
            ok, _ = _available(ws, c.fix.target)
            if ok:
                inv.recommended = Step("action", c.fix.text, c.fix.target)
                return
        if c.fix.kind == "existing":
            inv.recommended = Step("existing", c.fix.text, c.fix.target)
            return
        if c.fix.kind == "manual":
            inv.recommended = Step("manual", f"{c.title}. {c.fix.text}")
            return
    actionable = [c for c in inv.causes if c.fix.kind in ("manual", "existing", "action")
                  and not (c.key == "pending" and c.confidence == LOW)]
    if actionable:
        c = actionable[0]
        verb = {"action": "Check first, then", "existing": "Check first:", "manual": ""}[c.fix.kind]
        inv.recommended = Step("manual", (f"{c.title}: " + (f"{verb} " if verb else "") + c.fix.text).strip(),
                               c.fix.target if c.fix.kind == "existing" else "")
        return
    unexplained = inv.unexplained_cents or (inv.difference_cents if inv.source != "statement" else None)
    if unexplained:
        inv.recommended = Step("manual", f"No recorded fact explains {money(unexplained)}; the app will not guess. "
                               + ("Compare the statement with the posted journal for this account line by line, "
                                  "starting with the largest items." if inv.source == "statement" else
                                  "Check the source documents of the entries on this account, starting with the "
                                  "largest, or reconcile it against an outside record."))
    elif inv.difference_cents is None and inv.source == "none":
        inv.recommended = Step("none", "Nothing to explain from the records available"
                               + (": upload and reconcile the bank statement to compare with the bank."
                                  if inv.account_type == "asset" and month_end.CASHY.search(inv.account_name or "")
                                  else "."))
    else:
        waiting = [c for c in inv.causes if c.key == "pending"]
        inv.recommended = Step("none", ("No action needed: every difference is accounted for by items that will "
                                        "clear on their own." if inv.difference_cents else
                                        "No action needed: nothing is out of line.")
                               + (f" {len(waiting)} draft(s) for this account are waiting in the Review Queue and "
                                  "are not in any balance yet." if waiting else ""))


def _cite(inv: Investigation) -> None:
    seen, out = set(), []

    def add(r: Ref):
        if r.target not in seen:
            seen.add(r.target)
            out.append(r)
    add(Ref(nav.account(inv.account), f"account {inv.account}", inv.account_name))
    if inv.document_id:
        add(Ref(nav.document(inv.document_id), inv.document_name or f"document #{inv.document_id}",
                f"statement {inv.statement_start} to {inv.statement_end}"))
        add(Ref(nav.recon(inv.document_id, inv.account), "reconciliation",
                f"recorded {inv.reconciled_at[:16].replace('T', ' ')}"))
    for c in inv.causes:
        for r in c.refs:
            add(r)
    if inv.recommended.target and not inv.recommended.target.startswith("act:"):
        add(Ref(inv.recommended.target, inv.recommended.target.replace(":", " #"), ""))
    inv.citations = out


def _headline(inv: Investigation) -> str:
    if inv.focus_line and inv.focus_line.get("resolved"):
        return f"Statement line {inv.focus_line.get('line_ref')} is already {inv.focus_line['resolved']['status']}."
    top = next((c for c in inv.causes if c.fix.kind != "none"
                and not (c.key == "pending" and c.confidence == LOW)), None)
    if inv.difference_cents is None and top is None:
        waiting = sum(1 for c in inv.causes if c.key == "pending")
        return (f"Nothing out of line found for account {inv.account} from {inv.start} to {inv.end}."
                + (f" {waiting} draft(s) are waiting for review." if waiting else ""))
    lead = (f"Difference {money(inv.difference_cents)} ({inv.difference_label})." if inv.difference_cents is not None
            else "")
    if inv.unexplained_cents == 0 and top is None:
        return (lead + " Fully accounted for by items in transit; no correction needed.").strip()
    if top is None and inv.recommended.kind == "manual":
        return (lead + " No recorded fact explains it; nothing is guessed.").strip()
    if top is not None:
        return (lead + f" Most likely: {top.title[0].lower() + top.title[1:]} ({top.confidence} confidence).").strip()
    return (lead + " No recorded fact explains it.").strip()


# ------------------------------------------------------------------ the review note
def facts_digest(inv: Investigation) -> str:
    """The problem as found: the figures and the causes with the entries and statement lines involved.
    Deliberately NOT whether a fix has been drafted since, so drafting the fix and investigating again
    reports the same review note instead of raising a second one."""
    # Which line or amount the person clicked only changes the ORDER of the causes, not the finding,
    # so it is not part of the digest either (an amount asked about adds causes, which are).
    facts = [inv.account, inv.start, inv.end, inv.difference_cents, inv.unexplained_cents,
             sorted((c.key, tuple(r.target for r in c.refs if not r.target.startswith("proposal:")))
                    for c in inv.causes if c.key not in ("pending", "line_resolved"))]
    return hashlib.sha256(json.dumps(facts, default=str).encode()).hexdigest()[:12]


def finding_text(inv: Investigation) -> str:
    parts = [inv.headline]
    books = f"Books: account {inv.account} {inv.account_name} {money(inv.closing_cents)} at {inv.end}"
    if inv.source == "statement" and inv.statement_closing_cents is not None:
        books += (f"; statement '{inv.document_name}' closing {money(inv.statement_closing_cents)} at "
                  f"{inv.statement_end} (books {money(inv.books_at_statement_end_cents)} that day)")
        if inv.unexplained_cents is not None:
            books += (f"; in transit {money(inv.timing_cents)}, statement lines not in the books "
                      f"{money(inv.unrecorded_cents)}, unexplained {money(inv.unexplained_cents)}")
    else:
        books += f"; {inv.difference_label or 'no external source'}"
    parts.append(books + ".")
    for i, c in enumerate([c for c in inv.causes if c.fix.kind != "none"][:5], 1):
        parts.append(f"{i}. {c.title} ({c.confidence}): {c.why}")
    if inv.gaps:
        parts.append("Not read or not verified: " + " ".join(inv.gaps[:3]))
    text = " ".join(parts)
    return text if len(text) <= 1990 else text[:1987].rsplit(" ", 1)[0] + "..."


def note_payload(inv: Investigation) -> dict:
    entry_ids, docs = [], []
    for r in inv.citations:
        kind, args = nav.parse(r.target)
        if kind == "entry" and args and args[0].isdigit() and int(args[0]) not in entry_ids:
            entry_ids.append(int(args[0]))
        if kind in ("document", "recon") and args and args[0].isdigit() and int(args[0]) not in docs:
            docs.append(int(args[0]))
    severity = HIGH if (inv.unexplained_cents or any(c.confidence == HIGH and c.fix.kind in ("action", "manual")
                                                     for c in inv.causes)) else MEDIUM
    title = f"Investigation: account {inv.account} {inv.account_name}, {inv.start} to {inv.end}"
    return {"title": title[:160], "severity": severity, "finding": finding_text(inv),
            "rule": f"investigation:{inv.account}:{facts_digest(inv)}", "entry_ids": entry_ids[:50],
            "document_ids": docs[:50], "suggested_action": inv.recommended.text[:500],
            "period": f"{inv.start} to {inv.end}"}


def _record(ws: Workspace, actor: str, inv: Investigation) -> None:
    ids: list[int] = []
    if inv.needs_attention:
        payload = note_payload(inv)
        conn = ws.connect()
        try:
            existing = raised_findings(conn).get(fingerprint(payload))
        finally:
            conn.close()
        if existing:
            inv.note_id, inv.note_status = existing
        else:
            inv.note_id = submit_review_note(
                ws, AGENT_NAME, payload, f"Account discrepancy investigation of {inv.account} ({inv.start} to "
                f"{inv.end}). Read-only; every figure is from the books or a recorded reconciliation.",
                [{"type": "ledger", "journal_entry_id": e, "note": "cited by the investigation"}
                 for e in payload["entry_ids"][:20]])
            inv.note_status = "new"
            ids.append(inv.note_id)
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "agent.run", f"agent:{AGENT_NAME}", {
                **runctx.tag(), "instruction": f"Investigate account {inv.account} from {inv.start} to {inv.end}"
                + (f", amount {money(inv.focus_amount_cents)}" if inv.focus_amount_cents is not None else "")
                + (f", statement line {inv.focus_line.get('line_ref')}" if inv.focus_line else ""),
                "outcome": "proposed" if ids else "completed", "proposal_ids": ids,
                "sources": [r.label for r in inv.citations][:30], "exceptions": [],
                "message": inv.headline[:300]
                + (f" Review note #{inv.note_id} ({'new' if inv.note_status == 'new' else 'already raised'})."
                   if inv.note_id else "")})
    finally:
        conn.close()

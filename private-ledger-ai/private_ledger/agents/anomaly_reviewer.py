"""Anomaly reviewer: scans posted entries and documents for common issues and raises them for review.

Every rule is deterministic code over read-only views of the books (``controls.history``); no
model is involved, so the same books always give the same findings. Each finding becomes a
``review_note`` proposal that a named reviewer acknowledges or dismisses. A finding already raised
(waiting, or acknowledged) is not raised again. For an **exact duplicate** entry it also proposes
the reversal of the later copy, as an ordinary journal proposal linked to it (the reviewer
decides; approval refuses a second reversal of the same entry).

Rules:
* duplicate_entries   - two posted entries with the same lines within 3 days (not a reversal pair);
* reopened_period     - an entry dated inside a period that had already been locked when it was posted;
* negative_cash       - a cash/bank asset account with a credit balance at a month end;
* suspense_account    - lines on an "uncategorized" / "suspense" account;
* missing_support     - a manual entry of 1,000.00 or more that cites no document;
* round_amount        - a manual entry that is an exact multiple of 1,000.00 and cites no document;
* unusual_direction   - revenue debited or expense credited outside a reversal or refund;
* future_dated        - an entry dated after today;
* unused_document / document_not_indexed - documents nothing cites, or that cannot be searched.

It cannot approve, post, record matches or alter posted data: it only calls
``agents.proposals.submit_review_note`` and ``submit_journal_entry_proposal``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from private_ledger.agents import runctx
from private_ledger.agents.journal_drafter import read_chart
from private_ledger.agents.proposals import submit_journal_entry_proposal, submit_review_note
from private_ledger.controls import audit, history
from private_ledger.controls.corrections import REVERSAL, build_reversal_payload, posted_entry, reversal_links
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.reconciliation import account_balance_cents
from private_ledger.controls.review_notes import fingerprint, raised_findings
from private_ledger.controls.validation import validate_journal_entry
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace

AGENT_NAME = "anomaly-reviewer"
LARGE_CENTS = 100000            # 1,000.00
ROUND_CENTS = 100000
SUSPENSE = re.compile(r"uncategori[sz]ed|suspense|ask my accountant|clearing", re.I)
CASHY = re.compile(r"cash|bank|checking|savings|operating", re.I)
REFUNDISH = re.compile(r"refund|return|credit memo|reversal|correction|void", re.I)
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


@dataclass
class Finding:
    rule: str
    severity: str
    title: str
    finding: str
    entry_ids: list[int] = field(default_factory=list)
    document_ids: list[int] = field(default_factory=list)
    suggested_action: str = ""
    period: str = ""
    status: str = "new"              # queued | already_raised
    proposal_id: int | None = None
    correction_id: int | None = None
    exact: bool = False              # duplicate_entries: same date and same lines

    def payload(self) -> dict:
        p = {"title": self.title[:160], "severity": self.severity, "finding": self.finding[:2000], "rule": self.rule,
             "entry_ids": self.entry_ids, "document_ids": self.document_ids}
        if self.suggested_action:
            p["suggested_action"] = self.suggested_action
        if self.period:
            p["period"] = self.period
        return p


@dataclass
class AnomalyResult:
    status: str
    message: str
    findings: list[Finding] = field(default_factory=list)

    @property
    def proposal_ids(self) -> list[int]:
        return [i for f in self.findings for i in (f.proposal_id, f.correction_id) if i]


def _money(c: int) -> str:
    return f"{c / 100:,.2f}"


def _month_ends(first: str, last: str) -> list[str]:
    d = date.fromisoformat(first[:7] + "-01")
    end = date.fromisoformat(last)
    out = []
    while d <= end:
        nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
        out.append((nxt - timedelta(days=1)).isoformat())
        d = nxt
    return out


def find_anomalies(conn, date_from: str | None = None, date_to: str | None = None,
                   today: str | None = None) -> list[Finding]:
    """Pure read: every rule over the books. Returns findings, most serious first."""
    today = today or date.today().isoformat()
    entries = history.posted_entry_details(conn, date_from, date_to)
    reversed_pairs = history.reversal_pairs(conn)
    in_reversal = {e for pair in reversed_pairs for e in pair}
    out: list[Finding] = []

    # duplicate_entries
    seen = set()
    by_total: dict[int, list[dict]] = {}
    for e in entries:          # compare only entries with the same total: fast on large books
        by_total.setdefault(e["total_cents"], []).append(e)
    pairs = [(a, b) for group in by_total.values() for i, a in enumerate(group) for b in group[i + 1:]]
    for a, b in pairs:
        if frozenset({a["id"], b["id"]}) in reversed_pairs:
            continue
        gap = abs((date.fromisoformat(a["date"]) - date.fromisoformat(b["date"])).days)
        key = lambda e: sorted((ln["account"], ln["debit_cents"], ln["credit_cents"]) for ln in e["lines"])  # noqa
        if gap > 3 or key(a) != key(b) or (a["id"], b["id"]) in seen:
            continue
        seen.add((a["id"], b["id"]))
        exact = gap == 0
        out.append(Finding(
            "duplicate_entries", "high", f"Possible duplicate: journal entries #{a['id']} and #{b['id']}",
            f"Entries #{a['id']} ({a['date']}, '{a['memo']}') and #{b['id']} ({b['date']}, '{b['memo']}') have "
            f"the same lines, {_money(a['total_cents'])}" + (" on the same date." if exact else f", {gap} day(s) apart."),
            [a["id"], b["id"]], suggested_action=(f"If #{b['id']} is a copy, approve the proposed reversal of #{b['id']}."
                                                  if exact else "Check both against the source documents; reverse "
                                                  "the copy if it is one."), exact=exact))

    # reopened_period
    locks = history.lock_history(conn)
    for e in entries:
        for ts, to in locks:
            if to and e["date"] <= to and e["posted_at"] and e["posted_at"] > ts:
                out.append(Finding(
                    "reopened_period", "high", f"Entry #{e['id']} was posted into a closed period",
                    f"Entry #{e['id']} is dated {e['date']}, but that period had been locked through {to} on "
                    f"{ts[:10]}; it was posted on {e['posted_at'][:10]} after the lock was moved or cleared.",
                    [e["id"]], suggested_action="Confirm the reopening was intended and the closed-period reports "
                                                "were updated; lock the period again."))
                break

    # suspense_account / unusual_direction / missing_support / round_amount / future_dated
    for e in entries:
        is_reversal = e["id"] in in_reversal or e["memo"].lower().startswith("reversal of")
        has_doc = any(isinstance(c, dict) and (c.get("chunk_id") or c.get("type") == "document") for c in e["citations"])
        manual = e["source"].startswith("user:")
        for ln in e["lines"]:
            if SUSPENSE.search(ln["name"] or "") and not is_reversal:
                out.append(Finding("suspense_account", "medium", f"Entry #{e['id']} uses {ln['account']} {ln['name']}",
                                   f"Entry #{e['id']} ({e['date']}, '{e['memo']}') posts "
                                   f"{_money(ln['debit_cents'] or ln['credit_cents'])} to {ln['account']} {ln['name']}, "
                                   "a holding account.", [e["id"]],
                                   suggested_action="Reclassify it to the right account with a correcting entry."))
                break
        odd = [ln for ln in e["lines"] if (ln["type"] == "revenue" and ln["debit_cents"]) or
               (ln["type"] == "expense" and ln["credit_cents"])]
        if odd and not is_reversal and not REFUNDISH.search(e["memo"] or ""):
            ln = odd[0]
            side = "debited" if ln["debit_cents"] else "credited"
            out.append(Finding("unusual_direction", "low", f"Entry #{e['id']}: {ln['type']} account {side}",
                               f"Entry #{e['id']} ({e['date']}, '{e['memo']}') {side} {ln['type']} account "
                               f"{ln['account']} {ln['name']} by {_money(ln['debit_cents'] or ln['credit_cents'])}. That "
                               "is unusual outside a refund or correction.", [e["id"]],
                               suggested_action="Check the direction against the source document."))
        if manual and not has_doc and not is_reversal and e["total_cents"] >= LARGE_CENTS:
            out.append(Finding("missing_support", "medium", f"Entry #{e['id']} ({_money(e['total_cents'])}) cites no document",
                               f"Entry #{e['id']} ({e['date']}, '{e['memo']}') was entered by "
                               f"{e['source'].partition(':')[2]} for {_money(e['total_cents'])} without a supporting "
                               "document.", [e["id"]],
                               suggested_action="Upload the support (invoice, receipt, agreement) to Documents."))
            if e["total_cents"] % ROUND_CENTS == 0:
                out.append(Finding("round_amount", "low", f"Entry #{e['id']} is a round {_money(e['total_cents'])}",
                                   f"Entry #{e['id']} ({e['date']}, '{e['memo']}') is an exact multiple of 1,000.00 and "
                                   "cites no document. Round manual amounts are often estimates or placeholders.",
                                   [e["id"]], suggested_action="Confirm the amount against a document."))
        if e["date"] > today:
            out.append(Finding("future_dated", "medium", f"Entry #{e['id']} is dated in the future ({e['date']})",
                               f"Entry #{e['id']} ('{e['memo']}') is dated {e['date']}, after today ({today}).",
                               [e["id"]], suggested_action="Check the date; reverse and re-enter it if it is wrong."))

    # negative_cash (month ends in scope)
    if entries:
        cash_accounts = sorted({ln["account"] for e in entries for ln in e["lines"]
                                if ln["type"] == "asset" and CASHY.search(ln["name"] or "")})
        for acct in cash_accounts:
            for month_end in _month_ends(entries[0]["date"], entries[-1]["date"]):
                bal = account_balance_cents(conn, acct, month_end)
                if bal < 0:
                    out.append(Finding("negative_cash", "high", f"Account {acct} is negative at {month_end}",
                                       f"Cash account {acct} has a credit balance of {_money(-bal)} at {month_end}. A "
                                       "bank account cannot normally be overdrawn in the books: a deposit may be "
                                       "missing or a payment duplicated.", period=month_end[:7],
                                       suggested_action="Reconcile the account for that month."))
                    break

    # documents
    for d in history.document_usage(conn):
        if d["status"] in ("failed", "parsed", "received"):
            out.append(Finding("document_not_indexed", "medium", f"Document {d['name']} is not searchable",
                               f"'{d['name']}' has status {d['status']}: agents cannot read it.", document_ids=[d["id"]],
                               suggested_action="Retry indexing (Documents > Maintenance) or upload a readable copy."))
        elif d["status"] == "indexed" and d["cited_by"] == 0:
            out.append(Finding("unused_document", "low", f"Document {d['name']} supports no entry yet",
                               f"No proposal cites '{d['name']}'. It may hold transactions not yet recorded.",
                               document_ids=[d["id"]],
                               suggested_action="Use Draft entries from this document, or ignore if it is reference only."))
    out.sort(key=lambda f: (SEVERITY_ORDER[f.severity], f.rule, f.entry_ids, f.document_ids))
    return out


def run_anomaly_review(ws: Workspace, *, actor: str, date_from: str | None = None, date_to: str | None = None,
                       today: str | None = None) -> AnomalyResult:
    try:
        result = _run(ws, date_from, date_to, today)
    except Exception as exc:
        result = AnomalyResult("error", f"The anomaly review failed: {exc}")
    _record(ws, actor, date_from, date_to, result)
    return result


def _run(ws, date_from, date_to, today) -> AnomalyResult:
    conn = ws.connect()
    try:
        findings = find_anomalies(conn, date_from, date_to, today)
        raised = raised_findings(conn)
        lock = get_period_lock(conn)
        links = reversal_links(conn)
        dupes = {f.entry_ids[1]: posted_entry(conn, f.entry_ids[1]) for f in findings
                 if f.rule == "duplicate_entries" and f.exact and f.entry_ids[1] not in links}
    finally:
        conn.close()
    for f in findings:
        known = raised.get(fingerprint(f.payload()))
        if known:
            f.status, f.proposal_id = "already_raised", None
            f.suggested_action = f.suggested_action or ""
            f.finding += f" (already raised as proposal #{known[0]}, {known[1]})"
            continue
        cites = [{"type": "ledger", "journal_entry_id": e, "note": "concerned entry"} for e in f.entry_ids]
        f.proposal_id = submit_review_note(ws, AGENT_NAME, f.payload(), f"Rule '{f.rule}': {f.finding}"[:1000], cites)
        f.status = "queued"
        entry = dupes.get(f.entry_ids[1]) if f.rule == "duplicate_entries" else None
        if entry:
            day = entry["date"] if not lock or entry["date"] > lock else \
                (date.fromisoformat(lock) + timedelta(days=1)).isoformat()
            payload = build_reversal_payload(entry, day)
            if not validate_journal_entry(payload, read_chart(ws), lock).ok:   # never queue what cannot be approved
                f.suggested_action += " (The reversal could not be proposed automatically: check the period lock.)"
                continue
            f.correction_id = submit_journal_entry_proposal(
                ws, AGENT_NAME, payload,
                f"Reverses journal entry #{entry['id']}, an exact copy of #{f.entry_ids[0]} (same date and lines). "
                f"See review note #{f.proposal_id}. Approve only if #{entry['id']} is the copy.",
                [{"type": REVERSAL, "journal_entry_id": entry["id"], "entry_date": entry["date"], "memo": entry["memo"],
                  "amount": f"{entry['total_cents'] / 100:.2f}"},
                 {"type": "ledger", "journal_entry_id": f.entry_ids[0], "note": "the original it duplicates"}])
    queued = [f for f in findings if f.status == "queued"]
    msg = (f"Checked the books: {len(findings)} finding(s), {len(queued)} new review note(s) queued"
           + (f", {sum(1 for f in queued if f.correction_id)} reversal(s) proposed" if any(f.correction_id for f in queued)
              else "") + f", {len(findings) - len(queued)} already raised.")
    return AnomalyResult("proposed" if queued else "completed", msg, findings)


def _record(ws, actor, date_from, date_to, result: AnomalyResult) -> None:
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "agent.run", f"agent:{AGENT_NAME}", {**runctx.tag(),
                "instruction": f"Review posted entries and documents ({date_from or 'start'} to {date_to or 'latest'})",
                "outcome": result.status, "message": result.message[:500], "proposal_ids": result.proposal_ids,
                "sources": ["books: posted entries, period-lock history, documents list"],
                "exceptions": [],
                "findings": [{"rule": f.rule, "severity": f.severity, "title": f.title, "status": f.status,
                              "proposal_id": f.proposal_id, "correction_id": f.correction_id}
                             for f in result.findings][:100]})
    finally:
        conn.close()

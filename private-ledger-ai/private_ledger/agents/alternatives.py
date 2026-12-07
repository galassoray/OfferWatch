"""Alternative entry sketches: when automation cannot propose an entry with confidence, draft up to two
concrete alternatives from the client's own history, beside the "needs your judgment" note.

No model is used. A sketch copies the account structure of a similar POSTED two-line entry (a distinctive word
in common with its memo, such as the party or vendor name; generic words like "invoice" or a
month do not count; for a statement line also the same direction on the cash account), with the amount and the date
taken from the cited source. Each sketch must pass, in code, exactly what any agent draft passes
before it is queued:

* the validator (chart, balance, period lock);
* the evidence check: the amount must appear in the cited text (weak = not queued);
* the duplicate guard: nothing already posted or waiting;
* for a statement line: it records the line on the cash account with the same amount and direction.

Sketches are ordinary ``journal_entry`` proposals (through ``agents.proposals``) whose rationale says
they are an alternative and which past entry they follow; the reviewer approves at most one, or none.
With no similar history, nothing is sketched: fewer, higher-confidence proposals over volume.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import date

from private_ledger.agents import runctx
from private_ledger.agents.journal_drafter import read_chart
from private_ledger.agents.proposals import submit_journal_entry_proposal
from private_ledger.controls import audit, evidence, history
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.validation import validate_journal_entry
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace

AGENT_NAME = "alternative-sketcher"
MAX_SKETCHES = 2
# Words too generic to tie a document to a past entry (a shared "invoice" or "march" proves nothing).
GENERIC = {"invoice", "invoices", "receipt", "receipts", "total", "check", "cheque", "card", "cash", "sale", "sales",
           "amount", "bill", "bills", "billed", "thank", "thanks", "visit", "date", "dated", "account", "purchase",
           "order", "service", "services", "charge", "charges", "deposit", "transfer", "monthly", "client", "customer",
           "vendor", "company", "office", "january", "february", "march", "april", "june", "july", "august",
           "september", "october", "november", "december", "week", "year", "balance", "debit", "credit", "online",
           "mobile", "number", "copy", "page", "subtotal", "items", "item", "your", "please"}
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"], 1)}


@dataclass
class Sketch:
    proposal_id: int
    description: str              # "Dr 6000 Office supplies / Cr 1000 Operating cash 30.00, like journal entry #5"
    evidence: str


def first_date(text: str) -> str | None:
    """The first date written in ``text`` (ISO, 'April 9, 2026', '9 April 2026', '4/9/2026'), as ISO."""
    t = text or ""
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t)
    if m:
        return _iso(int(m[1]), int(m[2]), int(m[3]))
    m = re.search(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b", t)
    if m and m[1][:3].lower() in _MONTHS:
        return _iso(int(m[3]), _MONTHS[m[1][:3].lower()], int(m[2]))
    m = re.search(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})\b", t)
    if m and m[2][:3].lower() in _MONTHS:
        return _iso(int(m[3]), _MONTHS[m[2][:3].lower()], int(m[1]))
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", t)
    if m:
        return _iso(int(m[3]), int(m[1]), int(m[2]))
    return None


def _iso(y: int, m: int, d: int) -> str | None:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def _structures(conn, words: set[str], cash_account: str | None, inflow: bool | None) -> list[tuple]:
    """(debit account, credit account, example entry) from similar posted two-line entries, most used first."""
    seen: Counter = Counter()
    example: dict[tuple, history.PastEntry] = {}
    for e in history.posted_entries(conn):
        if len(e.lines) != 2:
            continue
        dr = next((a for a, d, _ in e.lines if d), None)
        cr = next((a for a, _, c in e.lines if c), None)
        if not dr or not cr:
            continue
        if cash_account is not None:
            if inflow is True and dr != cash_account:
                continue
            if inflow is False and cr != cash_account:
                continue
        overlap = len(words & (history.words(e.memo) - GENERIC))
        if not overlap:
            continue
        key = (dr, cr)
        seen[key] += overlap
        example[key] = e
    return [(dr, cr, example[(dr, cr)]) for (dr, cr), _ in seen.most_common(MAX_SKETCHES)]


def sketch_entries(ws: Workspace, *, source_text: str, citation: dict, amount_cents: int, entry_date: str | None,
                   words_text: str, actor: str, cash_account: str | None = None, inflow: bool | None = None,
                   label: str = "", extra_notes: list[str] | None = None) -> list[Sketch]:
    """Queue up to two alternative entries for one document or statement line; [] when the history
    offers nothing safe. ``citation`` is the document/statement citation stored with each sketch."""
    if amount_cents <= 0 or not entry_date:
        _record(ws, actor, label, [], "nothing to sketch: no amount or no date in the source")
        return []
    chart = read_chart(ws)
    words = history.words(words_text) - GENERIC
    conn = ws.connect()
    try:
        lock = get_period_lock(conn)
        structures = _structures(conn, words, cash_account, inflow)
        out: list[Sketch] = []
        amount = f"{amount_cents / 100:.2f}"
        for dr, cr, example in structures:
            payload = {"date": entry_date, "memo": f"{example.memo[:60]} (alternative from history)"[:200],
                       "lines": [{"account": dr, "debit": amount}, {"account": cr, "credit": amount}]}
            check = validate_journal_entry(payload, chart, lock)
            if not check.ok or check.entry is None:
                continue
            ev = evidence.assess_entry(check.entry, [source_text])
            if ev.strength == evidence.WEAK:
                continue
            dups = [d for d in history.find_duplicates(conn, check.entry)
                    if d["level"] in (history.DUPLICATE, history.LIKELY)]
            if dups:
                continue
            name = lambda c: getattr(chart.get(c), "name", "")  # noqa: E731
            desc = (f"Dr {dr} {name(dr)} / Cr {cr} {name(cr)} {amount_cents / 100:,.2f}, following journal entry "
                    f"#{example.ref} ('{example.memo[:60]}')")
            rationale = (f"Alternative sketch, not a confident draft: the amount and date come from the cited source; "
                         f"the accounts follow the client's past entry #{example.ref} ({example.date}, "
                         f"'{example.memo[:80]}'). Approve at most one alternative, or none.")
            notes = ["an alternative drafted from the client's history", *(extra_notes or [])]
            notes += [f"possible duplicate of proposal #{o.proposal_id} (another alternative for the same item): "
                      "approve only one" for o in out]
            pid = submit_journal_entry_proposal(ws, AGENT_NAME, payload, rationale,
                                                [citation, {"type": "alternative", "follows_entry": example.ref},
                                                 ev.as_citation(notes)])
            out.append(Sketch(pid, desc, ev.strength))
    finally:
        conn.close()
    _record(ws, actor, label, out, "" if out else "no similar posted entry gives a safe alternative")
    return out


def _record(ws: Workspace, actor: str, label: str, out: list[Sketch], why: str) -> None:
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "agent.run", f"agent:{AGENT_NAME}", {**runctx.tag(),
                "instruction": f"Sketch alternative entries for {label}"[:300],
                "outcome": "proposed" if out else "declined", "proposal_ids": [s.proposal_id for s in out],
                "message": "; ".join(s.description for s in out)[:500] if out else why,
                "sources": [label][:1], "evidence": ",".join(s.evidence for s in out)})
    finally:
        conn.close()


def sketch_for_document(ws: Workspace, document_id: int, actor: str) -> list[Sketch]:
    """Alternatives for one document: its largest amount (its total), its first written date, the
    accounts of similar past entries (memo words shared with the document's name and opening)."""
    from private_ledger.agents.transaction_assembler import amounts_in
    from private_ledger.controls.reconciliation import amount_appears_in
    from private_ledger.rag.answer import document_sources

    srcs = document_sources(ws, int(document_id))
    if not srcs:
        return []
    text = "\n".join(s.text for s in srcs)
    found = sorted(amounts_in(text), reverse=True)
    if not found:
        _record(ws, actor, srcs[0].document, [], "nothing to sketch: no amount in the document")
        return []
    total = found[0]
    chunk = next((s for s in srcs if amount_appears_in(s.text, total)), srcs[0])
    cite = {"type": "document", "tag": "S1", "chunk_id": chunk.chunk_id, "document": chunk.document,
            "locator": chunk.label, "excerpt": chunk.text[:240]}
    return sketch_entries(ws, source_text=chunk.text, citation=cite, amount_cents=total, entry_date=first_date(text),
                          words_text=f"{chunk.document} {text[:400]}", actor=actor, label=chunk.document)


def sketch_for_statement_line(ws: Workspace, line: dict, account: str, actor: str) -> list[Sketch]:
    """Alternatives for one bank-statement line missing from the books: the line's amount, direction
    and date on the cash account, the other side from similar past entries."""
    from private_ledger.controls.reconciliation import parse_signed_cents
    from private_ledger.rag.answer import chunk_sources

    srcs = chunk_sources(ws, [str(line.get("chunk_id") or "")])
    cents = parse_signed_cents(str(line.get("amount", "")).replace(" ", "")) or 0
    label = f"statement line {line.get('date', '')} {line.get('description', '')} {line.get('amount', '')}"
    if not srcs or not cents:
        _record(ws, actor, label, [], "nothing to sketch: the line has no cited source or amount")
        return []
    s = srcs[0]
    cite = {"type": "document", "tag": "S1", "chunk_id": s.chunk_id, "document": s.document, "locator": s.label,
            "excerpt": s.text[:240]}
    note = (f"records statement line {line.get('date')} '{line.get('description', '')}' {line.get('amount')} on "
            f"account {account}")
    return sketch_entries(ws, source_text=s.text, citation=cite, amount_cents=abs(cents),
                          entry_date=str(line.get("date") or "") or None, words_text=str(line.get("description", "")),
                          actor=actor, cash_account=account, inflow=cents > 0, label=label, extra_notes=[note])

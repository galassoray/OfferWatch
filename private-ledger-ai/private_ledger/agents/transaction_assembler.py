"""Transaction assembler: entry proposals from several documents about ONE transaction, recorded once.

Drafting each document on its own would record the same transaction two or three times. The
assembler looks at the documents together, works out IN CODE how their figures relate, reads what
the books already hold, and only then asks the model for the entry, which it checks again.

Patterns it recognises (deterministic, before any model call):

* **same** - every document shows the same amount: an invoice and the receipt for its payment, a
  bill and the payment confirmation, either with the bank statement. One entry whose total is that
  amount.
* **sum** - one document shows a total that is exactly the sum of one amount from each of the other
  documents (several receipts paid in one card charge; two checks banked as one deposit). Exactly
  one combination may add up, otherwise it is ambiguous. One entry for the total.
* **partial** - an invoice (or bill), a smaller payment that refers to it, and optionally a note or
  statement showing the remaining balance (invoice - payment). Up to TWO entries: the invoice for
  its full amount (unless the books already hold it) and the payment for what was paid. The balance
  stays open; nothing is invented for it.

Context from the books (read-only, ``controls.history``): posted entries and pending proposals with
the same amounts, and whether their memo carries the documents' reference (invoice number). An
invoice already recorded is not recorded again; a transaction already recorded is declined before
the model is asked. The model sees the same context.

Checks after drafting (one retry, then decline): the pattern's rules on counts, totals and what each
entry must cite; every document cited; and everything the journal drafter checks (validator, every
amount in the cited text, not already posted or waiting).

What it cannot do: approve, post, match or change anything; read another client's documents;
queue more than two entries; queue an entry whose amounts are not in the documents. A decline can
be handed to ``raise_note`` as a "needs your judgment" review note with the exact figures.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from private_ledger.agents import runctx
from private_ledger.agents.journal_drafter import (OUTPUT_SCHEMA, CompleteFn, _books, _check_entry, _Decline,
                                                   _fingerprint, build_messages, parse_reply, read_chart,
                                                   reply_entries)
from private_ledger.agents.proposals import submit_journal_entry_proposal
from private_ledger.controls import audit, history
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.reconciliation import amount_appears_in
from private_ledger.db import transaction
from private_ledger.rag.answer import Source, document_sources
from private_ledger.workspaces import Workspace

AGENT_NAME = "transaction-assembler"
MIN_DOCUMENTS, MAX_DOCUMENTS = 2, 4
MAX_CHUNKS_PER_DOC = 6
MAX_ATTEMPTS = 2
MAX_AMOUNTS_PER_DOC = 12          # bounds the "sum" search (12^3 combinations at most)
MIN_SHARED_CENTS = 100            # a shared "0.50" says nothing about being one transaction
_AMOUNT = re.compile(r"(?<![\d.,])\d{1,3}(?:,\d{3})+\.\d\d(?!\d)|(?<![\d.,])\d+\.\d\d(?!\d)")
_REF = re.compile(r"\b(?:invoice|inv|bill|ref(?:erence)?|order|po)\b\s*(?:no\.?|number|num|#)?\s*[:#]?\s*"
                  r"([A-Z]{0,4}-?\d[\w-]{1,15})", re.I)
_INVOICE_WORDS = re.compile(r"\b(invoice|bill to|amount due|total due|balance due)\b", re.I)
_PAYMENT_WORDS = re.compile(r"\b(paid|payment|received|remittance|receipt)\b", re.I)


@dataclass
class Grouping:
    """How the documents' figures relate (computed in code)."""
    pattern: str                                  # same | sum | partial
    totals: list[int]                             # allowed transaction totals (same) or [total] (sum)
    explanation: str
    references: list[str] = field(default_factory=list)
    invoice_doc: int | None = None                # partial
    payment_doc: int | None = None
    invoice_cents: int = 0
    payment_cents: int = 0
    balance_cents: int = 0
    balance_shown_in: list[str] = field(default_factory=list)


@dataclass
class AssemblyResult:
    status: str                        # proposed | declined | refused | error
    message: str
    document_ids: list[int] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    proposal_id: int | None = None                             # first proposal (kept for callers)
    entry_proposal_ids: list[int] = field(default_factory=list)
    shared_amounts: list[str] = field(default_factory=list)
    pattern: str = ""
    grouped_because: str = ""
    context: list[str] = field(default_factory=list)          # related records already in the books
    evidence: str = ""
    reasons: list[str] = field(default_factory=list)          # what is missing or conflicting
    check: str = ""                                           # what the reviewer should check
    figures: list[str] = field(default_factory=list)          # "invoice_2041.txt: 1,080.00" ...
    interpretations: list[str] = field(default_factory=list)  # most likely readings of a conflict
    note_proposal_id: int | None = None

    @property
    def proposal_ids(self) -> list[int]:
        return self.entry_proposal_ids + ([self.note_proposal_id] if self.note_proposal_id else [])


# ------------------------------------------------------------------ figures (pure)
def amounts_in(text: str) -> set[int]:
    """Every money amount written with two decimals in ``text``, in cents (absolute values)."""
    return {int(m.replace(",", "").replace(".", "")) for m in _AMOUNT.findall(text or "")}


def references_in(text: str) -> set[str]:
    """Reference numbers written next to 'invoice', 'bill', 'ref', 'order' or 'PO' (upper case)."""
    return {m.upper().strip("-") for m in _REF.findall(text or "")}


def _money(cents: int) -> str:
    return f"{cents / 100:,.2f}"


def _shared(texts: dict[int, str]) -> list[int]:
    sets = [amounts_in(t) for t in texts.values()]
    common = set.intersection(*sets) if sets else set()
    return sorted((c for c in common if c >= MIN_SHARED_CENTS), reverse=True)


def _top(text: str) -> list[int]:
    return sorted((c for c in amounts_in(text) if c >= MIN_SHARED_CENTS), reverse=True)[:MAX_AMOUNTS_PER_DOC]


def _sum_pattern(texts: dict[int, str], names: dict[int, str]) -> Grouping | None | str:
    """One document's amount = one amount from each other document. Grouping, None, or 'ambiguous'."""
    hits = []
    for agg in texts:
        others = [d for d in texts if d != agg]
        pools = [_top(texts[d])[:3] for d in others]     # a part is one of a document's largest amounts
        if not all(pools):
            continue
        for combo in itertools.product(*pools):
            total = sum(combo)
            if total in amounts_in(texts[agg]) and all(c != total for c in combo):
                hits.append((agg, total, dict(zip(others, combo))))
    unique = {(agg, total, tuple(sorted(parts.items()))) for agg, total, parts in hits}
    if not unique:
        return None
    if len(unique) > 1:
        return "ambiguous"
    agg, total, parts = next(iter(unique))
    parts = dict(parts)
    expl = (" + ".join(f"{_money(c)} ({names[d]})" for d, c in parts.items())
            + f" = {_money(total)} ({names[agg]})")
    return Grouping("sum", [total], f"the amounts add up: {expl}")


def _partial_pattern(texts: dict[int, str], names: dict[int, str], refs: dict[int, set]) -> Grouping | None:
    invoices = [d for d in texts if _INVOICE_WORDS.search(texts[d]) and not _PAYMENT_WORDS.search(
        texts[d].split("\n", 1)[0])]
    payments = [d for d in texts if _PAYMENT_WORDS.search(texts[d]) and d not in invoices]
    for inv in invoices:
        inv_total = max(_top(texts[inv]) or [0])
        for pay in payments:
            paid = max(_top(texts[pay]) or [0])
            if not inv_total or not paid or paid >= inv_total:
                continue
            balance = inv_total - paid
            shown = [names[d] for d in texts if d not in (inv, pay) and balance in amounts_in(texts[d])]
            shared_refs = sorted(refs[inv] & refs[pay])
            if not shared_refs and not shown:
                continue                 # nothing ties the payment to this invoice
            others = [d for d in texts if d not in (inv, pay)]
            if any(names[d] not in shown and not (refs[d] & refs[inv]) for d in others):
                continue                 # a third document that neither shows the balance nor the reference
            tie = (f"both refer to {', '.join(shared_refs)}" if shared_refs else "") + \
                  ((" and " if shared_refs else "") + f"{', '.join(shown)} shows the remaining balance" if shown else "")
            expl = (f"a partial payment: {names[inv]} totals {_money(inv_total)}, {names[pay]} pays {_money(paid)}, "
                    f"leaving {_money(balance)} open ({tie})")
            return Grouping("partial", [paid], expl, shared_refs, inv, pay, inv_total, paid, balance, shown)
    return None


def analyse(texts: dict[int, str], names: dict[int, str]) -> Grouping | str:
    """How the documents relate, or why they cannot be one transaction (a plain sentence)."""
    refs = {d: references_in(t) for d, t in texts.items()}
    common_refs = sorted(set.intersection(*refs.values())) if refs else []
    partial = _partial_pattern(texts, names, refs)
    shared = _shared(texts)
    if shared and not (partial and partial.invoice_cents not in shared):
        both = f"; all refer to {', '.join(common_refs)}" if common_refs else ""
        g = Grouping("same", shared, f"every document shows {_money(shared[0])}{both}", common_refs)
        return g
    if partial:
        return partial
    summed = _sum_pattern(texts, names)
    if summed == "ambiguous":
        return ("more than one combination of their amounts adds up to a total in another document, so the code "
                "cannot tell which amounts belong together")
    if isinstance(summed, Grouping):
        summed.references = common_refs
        return summed
    shown = "; ".join(f"{names[d]} shows " + (", ".join(_money(c) for c in _top(texts[d])[:4]) or "no amount")
                      for d in texts)
    return f"no amount appears in all {len(texts)} documents and none adds up ({shown})"


def book_context(conn, grouping: Grouping, refs: list[str]) -> tuple[list[str], dict[int, history.PastEntry]]:
    """Read-only: related posted entries and pending proposals, and which key amounts the books
    already hold for THESE documents (same amount AND the reference in the memo)."""
    keys = set(grouping.totals) | {grouping.invoice_cents, grouping.payment_cents} - {0}
    lines, recorded = [], {}
    for e in history.posted_entries(conn) + history.pending_journal_proposals(conn):
        if e.total_cents not in keys:
            continue
        ref_hit = any(r and r in (e.memo or "").upper() for r in refs)
        lines.append(e.describe() + (" (same reference)" if ref_hit else " (same amount only)"))
        if ref_hit:
            recorded.setdefault(e.total_cents, e)
    return lines[:8], recorded


# ------------------------------------------------------------------ auto grouping for Prepare everything
def candidate_groups(ws: Workspace, document_ids: list[int]) -> list[tuple[list[int], int]]:
    """Read-only: groups of 2-4 documents the assembler should look at together, as ``([ids], key
    cents)``. Same total (an invoice and its receipt); an invoice and a smaller payment that cite the
    same reference (a partial payment); documents whose totals add up to another document's total.
    Each document is in at most one group; the assembler itself still checks everything."""
    texts = {int(d): "\n".join(s.text for s in document_sources(ws, int(d))) for d in document_ids}
    texts = {d: t for d, t in texts.items() if t}
    used: set[int] = set()
    groups: list[tuple[list[int], int]] = []
    by_total: dict[int, list[int]] = {}
    for d, t in texts.items():
        top = _top(t)
        if top:
            by_total.setdefault(top[0], []).append(d)
    for cents, ids in sorted(by_total.items(), key=lambda kv: -kv[0]):
        if MIN_DOCUMENTS <= len(ids) <= MAX_DOCUMENTS:
            groups.append((ids, cents))
            used |= set(ids)
    refs = {d: references_in(t) for d, t in texts.items()}
    free = [d for d in texts if d not in used]
    for a, b in itertools.permutations(free, 2):
        if a in used or b in used:
            continue
        g = _partial_pattern({a: texts[a], b: texts[b]}, {a: str(a), b: str(b)}, refs)
        if g and g.references:
            groups.append(([a, b], g.payment_cents))
            used |= {a, b}
    free = [d for d in texts if d not in used]
    for agg in free:
        if agg in used:
            continue
        top = _top(texts[agg])
        if not top:
            continue
        for size in (2, 3):
            for combo in itertools.combinations([d for d in free if d != agg and d not in used], size):
                if sum(_top(texts[d])[0] for d in combo if _top(texts[d])) == top[0] and all(_top(texts[d]) for d in combo):
                    groups.append(([*combo, agg], top[0]))
                    used |= {agg, *combo}
                    break
            if agg in used:
                break
    return groups


# ------------------------------------------------------------------ the agent
def assemble_entry(ws: Workspace, document_ids: list[int], *, complete: CompleteFn, chat_model: str, actor: str,
                   instruction: str = "", raise_note: Callable[..., int | None] | None = None
                   ) -> AssemblyResult:
    ids = list(dict.fromkeys(int(i) for i in document_ids))
    res = AssemblyResult("declined", "", ids)
    instruction = " ".join((instruction or "").split())
    sources: list[Source] = []
    try:
        if not MIN_DOCUMENTS <= len(ids) <= MAX_DOCUMENTS:
            res.status = "refused"
            raise _Decline(f"choose {MIN_DOCUMENTS} to {MAX_DOCUMENTS} documents that describe one transaction")
        per_doc: dict[int, list[Source]] = {}
        for doc_id in ids:
            got = document_sources(ws, doc_id)
            if not got:
                res.status = "refused"
                raise _Decline(f"document #{doc_id} is not an indexed document of this client")
            per_doc[doc_id] = got
        names = {d: per_doc[d][0].document for d in ids}
        res.names = [names[d] for d in ids]
        texts = {d: "\n".join(s.text for s in per_doc[d]) for d in ids}
        res.figures = [f"{names[d]}: " + (", ".join(_money(c) for c in _top(texts[d])[:4]) or "no amount")
                       for d in ids]
        g = analyse(texts, names)
        if isinstance(g, str):
            res.reasons = [g]
            res.interpretations = _interpretations(texts, names)
            res.check = ("Check that these documents are about the same transaction. If the amounts differ "
                         "(a partial payment, a discount, a fee taken out), record each part with its own entry.")
            raise _Decline(g)
        res.pattern, res.grouped_because = g.pattern, g.explanation
        res.shared_amounts = [_money(c) for c in (g.totals if g.pattern != "partial" else
                                                  [g.invoice_cents, g.payment_cents])]
        conn = ws.connect()
        try:
            res.context, recorded = book_context(conn, g, g.references)
        finally:
            conn.close()
        main = g.payment_cents if g.pattern == "partial" else g.totals[0]
        if main in recorded:
            e = recorded[main]
            res.reasons = [f"this transaction is already in the books: {e.describe()}"]
            raise _Decline(res.reasons[0])
        # Read the sections that carry a key amount first (a long statement has many sections).
        keys = set(g.totals) | {g.invoice_cents, g.balance_cents} - {0}
        tag_doc: dict[str, int] = {}
        for doc_id in ids:
            chunks = per_doc[doc_id]
            ranked = sorted(chunks, key=lambda s: not any(amount_appears_in(s.text, c) for c in keys))
            for s in sorted(ranked[:MAX_CHUNKS_PER_DOC], key=chunks.index):
                tag = f"S{len(sources) + 1}"
                sources.append(Source(tag, s.chunk_id, s.document, s.label, s.score, s.text))
                tag_doc[tag] = doc_id
        invoice_recorded = recorded.get(g.invoice_cents) if g.pattern == "partial" else None
        res.status, res.message = _draft(ws, res, g, ids, names, sources, tag_doc, texts, instruction, complete,
                                         invoice_recorded)
    except _Decline as exc:
        if res.status not in ("refused",):
            res.status = "declined"
        if not res.reasons:
            res.reasons = [str(exc)]
        res.message = f"No proposal made: {exc}"
    except Exception as exc:  # model down, ... -> report, never half-submit
        res.status, res.message = "error", f"Assembly failed: {exc}"
    already = any(r.startswith("this transaction is already in the books") for r in res.reasons)
    if res.status == "declined" and raise_note is not None and not already:
        res.note_proposal_id = raise_note(*judgment_note(res))
    if res.note_proposal_id:
        res.message += f" A review note (#{res.note_proposal_id}) explains what needs your judgment."
    _record(ws, actor, instruction or "Assemble one entry from the selected documents", res, sources, chat_model)
    return res


def _interpretations(texts: dict[int, str], names: dict[int, str]) -> list[str]:
    """The most likely readings when the figures do not tie (shown in the judgment note)."""
    tops = {d: _top(t)[:1] for d, t in texts.items()}
    vals = sorted((v[0], d) for d, v in tops.items() if v)
    out = []
    if len(vals) >= 2:
        (low, dl), (high, dh) = vals[0], vals[-1]
        diff = high - low
        out.append(f"a partial payment or a discount: {names[dl]} ({_money(low)}) is {_money(diff)} less than "
                   f"{names[dh]} ({_money(high)})")
        out.append(f"a fee taken out: {_money(diff)} may have been deducted before the money arrived")
    out.append("different transactions: the documents may simply not belong together")
    return out


def _draft(ws, res: AssemblyResult, g: Grouping, ids, names, sources, tag_doc, texts, instruction, complete,
           invoice_recorded) -> tuple[str, str]:
    chart = read_chart(ws)
    conn = ws.connect()
    try:
        lock = get_period_lock(conn)
        books = _books(conn, " ".join(res.names) + " " + instruction, sources)
    finally:
        conn.close()
    listing = "\n".join(f"- {names[d]}: " + ", ".join(t for t, x in tag_doc.items() if x == d) for d in ids)
    context_lines = "\n".join(f"- {c}" for c in res.context) or "- (nothing related found)"
    if g.pattern == "partial":
        inv, pay = names[g.invoice_doc], names[g.payment_doc]
        if invoice_recorded is not None:
            task_rule = (f"The invoice {inv} ({_money(g.invoice_cents)}) is ALREADY in the books "
                         f"({invoice_recorded.describe()}). Propose exactly ONE entry: the payment of "
                         f"{_money(g.payment_cents)} from {pay}, against the account the invoice was recorded to. "
                         f"Do not record the invoice again. The balance {_money(g.balance_cents)} stays open.")
            allowed = {g.payment_cents}
        else:
            task_rule = (f"Propose at most TWO entries: (1) the invoice {inv} for its full amount "
                         f"{_money(g.invoice_cents)}, citing it; (2) the payment of {_money(g.payment_cents)} from "
                         f"{pay}, citing it. Do not record the balance {_money(g.balance_cents)}: it stays open.")
            allowed = {g.payment_cents, g.invoice_cents}
    else:
        task_rule = (f"Propose exactly ONE entry that records this transaction once (not once per document), for "
                     f"{_money(g.totals[0])}" + (" (or another amount every document shows)" if len(g.totals) > 1
                                                 else "") + ". Cite at least one section of EVERY document listed.")
        allowed = set(g.totals)
    context = (f"These {len(ids)} documents describe ONE transaction:\n{listing}\n"
               f"How they relate (checked in code): {g.explanation}.\n"
               f"Amounts shown in every document: {', '.join(res.shared_amounts) or 'none'}.\n"
               f"Related records already in the books:\n{context_lines}\n{task_rule}\n"
               "If the documents describe different transactions or conflict (different amounts, parties or dates), "
               "reply no_entry and say exactly what conflicts.")
    task = instruction or "Record the transaction these documents describe, once."
    messages = build_messages(task, sources, chart, books, context)
    last = ""
    max_entries = 2 if g.pattern == "partial" and invoice_recorded is None else 1
    for attempt in range(1, MAX_ATTEMPTS + 1):
        raw = complete(messages, OUTPUT_SCHEMA)
        problems: list[str] = []
        try:
            reply = parse_reply(raw)
        except _Decline as exc:
            reply, problems = {}, [str(exc)]
        if reply.get("decision") == "no_entry":
            why = str(reply.get("reason") or "the model found no single transaction in these documents")
            res.reasons = [f"the documents do not clearly support one entry: {why}"]
            res.interpretations = _interpretations(texts, names)
            res.check = "Read the documents side by side: same party, same amount, same transaction?"
            raise _Decline(res.reasons[0])
        entries = reply_entries(reply) if reply else []
        if not problems and not 1 <= len(entries) <= max_entries:
            problems.append(f"{'exactly one entry is' if max_entries == 1 else 'one or two entries are'} required "
                            f"({len(entries)} were drafted)")
        checked = []
        if not problems:
            conn = ws.connect()
            try:
                keys: dict[tuple, int] = {}
                for n, raw_entry in enumerate(entries, 1):
                    d, entry = _check_entry(conn, n, raw_entry, sources, chart, lock, None, keys)
                    if entry is not None:
                        keys[_fingerprint(entry)] = n
                    checked.append((d, entry))
            finally:
                conn.close()
            problems += [p for d, _ in checked for p in d.problems]
            cited = {tag_doc.get(c["tag"]) for d, _ in checked for c in d.citations}
            # Every document must be cited, except an invoice already in the books (its entry covers it).
            exempt = {g.invoice_doc} if invoice_recorded is not None else set()
            missing = [names[d] for d in ids if d not in cited and d not in exempt]
            if missing:
                problems.append("it does not cite " + ", ".join(missing))
            totals = [e.total_cents for _, e in checked if e is not None]
            for t in totals:
                if t not in allowed:
                    lacking = [names[d] for d in ids if not amount_appears_in(texts[d], t)]
                    problems.append(f"an entry totals {_money(t)}, which is not the transaction's amount ("
                                    + ", ".join(_money(c) for c in sorted(allowed, reverse=True))
                                    + ")" + (f"; {', '.join(lacking)} does not show it" if lacking else ""))
            if g.pattern == "partial" and totals and g.payment_cents not in totals:
                problems.append(f"no entry records the payment of {_money(g.payment_cents)}")
            if g.pattern == "partial" and len(set(totals)) < len(totals):
                problems.append("the invoice and the payment must be separate entries with different totals")
            if g.pattern == "partial":
                for d, e in checked:
                    if e is None:
                        continue
                    need = g.payment_doc if e.total_cents == g.payment_cents else g.invoice_doc
                    if need not in {tag_doc.get(c["tag"]) for c in d.citations}:
                        problems.append(f"the {_money(e.total_cents)} entry must cite {names[need]}")
            if not problems and checked:
                res.evidence = "moderate" if any(d.evidence["strength"] != "strong" for d, _ in checked) else "strong"
                assembly = {"type": "assembly", "document_ids": ids, "documents": res.names, "pattern": g.pattern,
                            "grouped_because": g.explanation, "shared_amounts": res.shared_amounts[:5],
                            "references": g.references[:5], "context": res.context[:5]}
                for d, _ in checked:
                    pid = submit_journal_entry_proposal(ws, AGENT_NAME, d.payload, d.rationale,
                                                        d.citations + [assembly, d.evidence])
                    res.entry_proposal_ids.append(pid)
                res.proposal_id = res.entry_proposal_ids[0]
                what = (f"{len(checked)} entries (invoice and partial payment)" if len(checked) == 2 else "one entry")
                return "proposed", (f"Proposal{'s' if len(checked) > 1 else ''} "
                                    f"{', '.join(f'#{p}' for p in res.entry_proposal_ids)} queued for human review: "
                                    f"{what} assembled from {len(ids)} documents ({', '.join(res.names)}). Grouped "
                                    f"because {g.explanation}.")
        last = "; ".join(problems)
        if attempt < MAX_ATTEMPTS:
            messages = messages + [{"role": "assistant", "content": raw},
                                   {"role": "user", "content": "The entries were rejected by the checks: " + last +
                                    ". Return the JSON object with corrected entries, or no_entry if the documents "
                                    "do not support them."}]
    res.reasons = [last]
    res.interpretations = _interpretations(texts, names)
    res.check = ("Check which amounts and accounts the documents support. A partial payment, a discount or a "
                 "fee taken out means the totals differ: record each part with its own entry. If the documents "
                 "describe more than one transaction, draft each document on its own.")
    raise _Decline(last)


def judgment_note(res: AssemblyResult) -> tuple[dict, str, list]:
    """A "needs your judgment" review note for a declined assembly: the exact figures, what conflicts,
    the most likely readings and the check to make. It changes nothing in the books."""
    names = ", ".join(res.names) or ", ".join(f"#{d}" for d in res.document_ids)
    finding = (f"These documents were selected as one transaction, but no entry was proposed: "
               + "; ".join(res.reasons) + ". Figures: " + "; ".join(res.figures)
               + (". Most likely: " + "; or ".join(res.interpretations) if res.interpretations else "") + ".")
    payload = {"title": f"Needs your judgment: {names}"[:160], "severity": "medium",
               "rule": "assembly:needs_judgment", "entry_ids": [], "document_ids": res.document_ids,
               "finding": finding[:2000],
               "suggested_action": (res.check or "Review the documents and record the transaction by hand if "
                                    "appropriate.")[:500]}
    rationale = "The transaction assembler could not propose an entry from these documents; a person should decide."
    return payload, rationale, [{"type": "document", "document": n, "locator": "whole document"} for n in res.names]


def _record(ws: Workspace, actor: str, instruction: str, res: AssemblyResult, sources: list[Source],
            chat_model: str) -> None:
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "agent.run", f"agent:{AGENT_NAME}", {**runctx.tag(),
                "instruction": instruction[:500], "mode": "assembly", "document_ids": res.document_ids,
                "outcome": res.status, "proposal_id": res.proposal_id, "proposal_ids": res.proposal_ids,
                "pattern": res.pattern, "grouped_because": res.grouped_because[:300],
                "evidence": res.evidence, "message": res.message[:500], "reasons": res.reasons[:5],
                "shared_amounts": res.shared_amounts[:5], "context": res.context[:5],
                "sources": [s.chunk_id for s in sources],
                "source_labels": [f"{s.document} ({s.label})" for s in sources][:20], "chat_model": chat_model})
    finally:
        conn.close()

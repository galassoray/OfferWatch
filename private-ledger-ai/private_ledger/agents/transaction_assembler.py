"""Transaction assembler: ONE journal entry proposal from several documents about the same transaction.

Typical sets: an invoice and the receipt for its payment; a bill and the payment confirmation; an
invoice, a receipt and the bank statement that shows the money moving. Drafting each document on
its own would record the same transaction two or three times; the assembler records it once and
cites every document.

What it does, in order:

1. **Isolation (code, before any model call).** Every selected document must be an indexed
   document of THIS client (``document_sources`` reads only this client's database). Otherwise
   it refuses.
2. **Do they share an amount? (code, before any model call).** At least one amount must appear
   in every selected document. If none does, the documents cannot be one transaction as far as
   the code can tell: it declines and says what each document shows.
3. **Draft (model).** The journal drafter's prompt, chart and books context, with the instruction
   to propose exactly one entry that records the transaction once and cites every document.
4. **Check (code), then one retry with the problems explained:**
   - exactly one entry;
   - it cites at least one section of EVERY selected document;
   - its total appears in every document (an invoice for 1,080.00 and a receipt for 1,000.00 are
     not one fully paid transaction: that is a judgment note, not an entry);
   - and everything the drafter checks: the validator (chart, balance, period lock), evidence
     (every amount appears in the cited text), duplicates (not already posted or waiting).
5. **Submit** one ``journal_entry`` proposal through ``agents.proposals`` with the evidence
   check and an ``assembly`` citation listing the documents and the shared amount; or **decline**
   with the exact reasons. A decline can be handed to ``raise_note`` as a "needs your judgment"
   review note that says what is missing or conflicting and what to check.

What it cannot do: approve, post, match or change anything; read another client's documents;
queue more than one entry; queue an entry whose amounts are not in the documents.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from private_ledger.agents import runctx
from private_ledger.agents.journal_drafter import (OUTPUT_SCHEMA, CompleteFn, _books, _check_entry, _Decline,
                                                   build_messages, parse_reply, read_chart, reply_entries)
from private_ledger.agents.proposals import submit_journal_entry_proposal
from private_ledger.controls import audit
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.reconciliation import amount_appears_in
from private_ledger.db import transaction
from private_ledger.rag.answer import Source, document_sources
from private_ledger.workspaces import Workspace

AGENT_NAME = "transaction-assembler"
MIN_DOCUMENTS, MAX_DOCUMENTS = 2, 4
MAX_CHUNKS_PER_DOC = 6
MAX_ATTEMPTS = 2
MIN_SHARED_CENTS = 100            # a shared "0.50" says nothing about being one transaction
_AMOUNT = re.compile(r"(?<![\d.,])\d{1,3}(?:,\d{3})+\.\d\d(?!\d)|(?<![\d.,])\d+\.\d\d(?!\d)")


@dataclass
class AssemblyResult:
    status: str                        # proposed | declined | refused | error
    message: str
    document_ids: list[int] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    proposal_id: int | None = None
    shared_amounts: list[str] = field(default_factory=list)
    evidence: str = ""
    reasons: list[str] = field(default_factory=list)          # what is missing or conflicting
    check: str = ""                                           # what the reviewer should check
    note_proposal_id: int | None = None

    @property
    def proposal_ids(self) -> list[int]:
        return [p for p in (self.proposal_id, self.note_proposal_id) if p]


def amounts_in(text: str) -> set[int]:
    """Every money amount written with two decimals in ``text``, in cents (absolute values)."""
    return {int(m.replace(",", "").replace(".", "")) for m in _AMOUNT.findall(text or "")}


def _money(cents: int) -> str:
    return f"{cents / 100:,.2f}"


def _shared(texts: dict[int, str]) -> list[int]:
    sets = [amounts_in(t) for t in texts.values()]
    common = set.intersection(*sets) if sets else set()
    return sorted((c for c in common if c >= MIN_SHARED_CENTS), reverse=True)


def candidate_groups(ws: Workspace, document_ids: list[int]) -> list[tuple[list[int], int]]:
    """Read-only: documents whose largest amount (their total) is the same, 2-4 per group, as
    ``([ids], total_cents)``. Used by Prepare everything to offer assembly; the assembler itself
    still checks everything."""
    totals: dict[int, list[int]] = {}
    for doc_id in document_ids:
        text = "\n".join(s.text for s in document_sources(ws, int(doc_id)))
        found = [c for c in amounts_in(text) if c >= MIN_SHARED_CENTS]
        if found:
            totals.setdefault(max(found), []).append(int(doc_id))
    return [(ids, cents) for cents, ids in sorted(totals.items(), key=lambda kv: -kv[0])
            if MIN_DOCUMENTS <= len(ids) <= MAX_DOCUMENTS]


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
        res.names = [per_doc[d][0].document for d in ids]
        texts = {d: "\n".join(s.text for s in per_doc[d]) for d in ids}
        shared = _shared(texts)
        res.shared_amounts = [_money(c) for c in shared]
        if not shared:
            shown = "; ".join(f"{per_doc[d][0].document} shows "
                              + (", ".join(_money(c) for c in sorted(amounts_in(texts[d]), reverse=True)[:4]) or
                                 "no amount")
                              for d in ids)
            res.reasons = [f"no amount appears in all {len(ids)} documents ({shown})"]
            res.check = ("Check that these documents are about the same transaction. If the amounts differ "
                         "(a partial payment, a discount, a fee taken out), record each part with its own entry.")
            raise _Decline(res.reasons[0])
        # Read the sections that carry a shared amount first (a long statement has many sections).
        tag_doc: dict[str, int] = {}
        for doc_id in ids:
            chunks = per_doc[doc_id]
            ranked = sorted(chunks, key=lambda s: not any(amount_appears_in(s.text, c) for c in shared))
            for s in sorted(ranked[:MAX_CHUNKS_PER_DOC], key=chunks.index):
                tag = f"S{len(sources) + 1}"
                sources.append(Source(tag, s.chunk_id, s.document, s.label, s.score, s.text))
                tag_doc[tag] = doc_id
        res.status, res.message = _draft(ws, res, ids, sources, tag_doc, shared, texts, instruction, complete)
    except _Decline as exc:
        if res.status not in ("refused",):
            res.status = "declined"
        if not res.reasons:
            res.reasons = [str(exc)]
        res.message = f"No proposal made: {exc}"
    except Exception as exc:  # model down, ... -> report, never half-submit
        res.status, res.message = "error", f"Assembly failed: {exc}"
    if res.status == "declined" and raise_note is not None:
        res.note_proposal_id = raise_note(*judgment_note(res))
    if res.note_proposal_id:
        res.message += f" A review note (#{res.note_proposal_id}) explains what needs your judgment."
    _record(ws, actor, instruction or "Assemble one entry from the selected documents", res, sources, chat_model)
    return res


def _draft(ws, res: AssemblyResult, ids, sources, tag_doc, shared, texts, instruction, complete) -> tuple[str, str]:
    chart = read_chart(ws)
    conn = ws.connect()
    try:
        lock = get_period_lock(conn)
        books = _books(conn, " ".join(res.names) + " " + instruction, sources)
    finally:
        conn.close()
    listing = "\n".join(f"- {res.names[i]}: " + ", ".join(t for t, d in tag_doc.items() if d == doc_id)
                        for i, doc_id in enumerate(ids))
    context = (f"These {len(ids)} documents are meant to describe ONE transaction:\n{listing}\n"
               f"Amounts shown in every document: {', '.join(_money(c) for c in shared[:5])}.\n"
               "Propose exactly ONE entry that records this transaction once (not once per document). Cite at least "
               "one section of EVERY document listed. If the documents describe different transactions or conflict "
               "(different amounts, parties or dates), reply no_entry and say exactly what conflicts.")
    task = instruction or "Record the single transaction these documents describe, once."
    messages = build_messages(task, sources, chart, books, context)
    last = ""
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
            res.check = "Read the documents side by side: same party, same amount, same transaction?"
            raise _Decline(res.reasons[0])
        entries = reply_entries(reply) if reply else []
        if not problems and len(entries) != 1:
            problems.append(f"exactly one entry is required ({len(entries)} were drafted)")
        if not problems:
            conn = ws.connect()
            try:
                d, entry = _check_entry(conn, 1, entries[0], sources, chart, lock, None, {})
            finally:
                conn.close()
            problems += d.problems
            cited = {tag_doc.get(c["tag"]) for c in d.citations}
            missing = [res.names[i] for i, doc_id in enumerate(ids) if doc_id not in cited]
            if missing:
                problems.append("it does not cite " + ", ".join(missing))
            if entry is not None and entry.total_cents not in shared:
                lacking = [res.names[i] for i, doc_id in enumerate(ids)
                           if not amount_appears_in(texts[doc_id], entry.total_cents)]
                problems.append(f"the entry totals {_money(entry.total_cents)}, but "
                                + (", ".join(lacking) if lacking else "not every document")
                                + " does not show that amount (amounts in every document: "
                                + ", ".join(_money(c) for c in shared[:3]) + ")")
            if not problems and entry is not None:
                res.evidence = d.evidence["strength"]
                assembly = {"type": "assembly", "document_ids": ids, "documents": res.names,
                            "shared_amounts": res.shared_amounts[:5]}
                res.proposal_id = submit_journal_entry_proposal(ws, AGENT_NAME, d.payload, d.rationale,
                                                                d.citations + [assembly, d.evidence])
                return "proposed", (f"Proposal {res.proposal_id} queued for human review: one entry assembled from "
                                    f"{len(ids)} documents ({', '.join(res.names)}).")
        last = "; ".join(problems)
        if attempt < MAX_ATTEMPTS:
            messages = messages + [{"role": "assistant", "content": raw},
                                   {"role": "user", "content": "The entry was rejected by the checks: " + last +
                                    ". Return the JSON object with ONE corrected entry, or no_entry if the documents "
                                    "do not support one transaction."}]
    res.reasons = [last]
    res.check = ("Check which amounts and accounts the documents support. A partial payment, a discount or a "
                 "fee taken out means the totals differ: record each part with its own entry. If the documents "
                 "describe more than one transaction, draft each document on its own.")
    raise _Decline(last)


def judgment_note(res: AssemblyResult) -> tuple[dict, str, list]:
    """A "needs your judgment" review note for a declined assembly: what is missing or conflicting,
    and what to check. It changes nothing in the books."""
    names = ", ".join(res.names) or ", ".join(f"#{d}" for d in res.document_ids)
    payload = {"title": f"Needs your judgment: {names}"[:160], "severity": "medium",
               "rule": "assembly:needs_judgment", "entry_ids": [], "document_ids": res.document_ids,
               "finding": (f"These documents were selected as one transaction, but no entry was proposed: "
                           + "; ".join(res.reasons))[:2000],
               "suggested_action": (res.check or "Review the documents and record the transaction by hand if "
                                    "appropriate.")[:500]}
    rationale = "The transaction assembler could not propose one entry from these documents; a person should decide."
    return payload, rationale, [{"type": "document", "document": n, "locator": "whole document"} for n in res.names]


def _record(ws: Workspace, actor: str, instruction: str, res: AssemblyResult, sources: list[Source],
            chat_model: str) -> None:
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "agent.run", f"agent:{AGENT_NAME}", {**runctx.tag(),
                "instruction": instruction[:500], "mode": "assembly", "document_ids": res.document_ids,
                "outcome": res.status, "proposal_id": res.proposal_id, "proposal_ids": res.proposal_ids,
                "evidence": res.evidence, "message": res.message[:500], "reasons": res.reasons[:5],
                "shared_amounts": res.shared_amounts[:5], "sources": [s.chunk_id for s in sources],
                "source_labels": [f"{s.document} ({s.label})" for s in sources][:20], "chat_model": chat_model})
    finally:
        conn.close()

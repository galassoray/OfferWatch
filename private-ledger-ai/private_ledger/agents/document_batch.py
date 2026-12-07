"""Batch document processing: "Process new documents" / "Process selected documents".

For each document, in one user-triggered run, it composes two existing agents:

1. the **document summarizer** - a cited summary and a suggested document type (verified facts
   only), stored as an audit note;
2. the **journal drafter** in document mode - balanced entries the document supports, each through
   the drafter's own checks (validator and period lock, every amount in the cited text, no
   duplicate of a posted entry or a waiting proposal). Weak or duplicate drafts are declined,
   never queued.

Bank and card statements are recognised deterministically and are **not** drafted from here: a
statement is reconciled with *Process end to end*, which knows which lines are already in the books.

Every document gets a plain status: *entries proposed*, *summarized* (no entry the document
clearly supports), *declined*, *statement - reconcile it*, *skipped* or *error*. The run stops
cooperatively between documents when the user asks. One ``agent.run`` summary event (batch kind
``document-batch``) lists each document and the proposals it produced; every child run carries
the same batch id.

It cannot approve, post, match or change anything: it receives only the two agent functions,
which only enqueue proposals or write audit notes.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field

from private_ledger.agents import judgment, runctx
from private_ledger.agents.statement_processor import check_statement
from private_ledger.controls import audit, history
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace

AGENT_NAME = "document-batch"
MAX_DOCUMENTS = 25

STATUS_TEXT = {"entries_proposed": "Entries proposed", "summarized": "Summarized, no entry proposed",
               "declined": "Declined", "statement": "Bank statement: reconcile it", "skipped": "Skipped",
               "error": "Error", "stopped": "Not processed (stopped)"}


@dataclass
class DocOutcome:
    document_id: int
    name: str
    status: str
    doc_type: str = ""
    type_check: str = ""
    summary: str = ""
    proposal_ids: list[int] = field(default_factory=list)
    evidence: str = ""
    message: str = ""
    note_proposal_id: int | None = None        # a "needs your judgment" review note, when one was raised

    @property
    def status_text(self) -> str:
        return STATUS_TEXT.get(self.status, self.status)


@dataclass
class BatchResult:
    batch_id: str = ""
    outcomes: list[DocOutcome] = field(default_factory=list)
    stopped: bool = False
    message: str = ""

    @property
    def entry_proposal_ids(self) -> list[int]:
        return [p for o in self.outcomes for p in o.proposal_ids]

    @property
    def note_proposal_ids(self) -> list[int]:
        return [o.note_proposal_id for o in self.outcomes if o.note_proposal_id]

    @property
    def proposal_ids(self) -> list[int]:
        """Everything this run queued: journal entries, then judgment notes."""
        return self.entry_proposal_ids + self.note_proposal_ids

    def count(self, status: str) -> int:
        return sum(o.status == status for o in self.outcomes)


def processed_document_ids(ws: Workspace) -> set[int]:
    """Documents an earlier document batch already processed (read-only, from the audit trail)."""
    conn = ws.connect()
    try:
        done: set[int] = set()
        for r in conn.execute("SELECT details FROM audit_log WHERE action = 'agent.run' AND target = ?",
                              (f"agent:{AGENT_NAME}",)):
            try:
                done |= {d["document_id"] for d in json.loads(r["details"]).get("documents", [])
                         if d.get("status") not in ("error", "stopped")}
            except (ValueError, KeyError, TypeError):
                continue
        return done
    finally:
        conn.close()


def new_document_ids(ws: Workspace) -> list[int]:
    """Indexed documents that no proposal cites and no earlier batch processed."""
    conn = ws.connect()
    try:
        usage = history.document_usage(conn)
    finally:
        conn.close()
    done = processed_document_ids(ws)
    return [d["id"] for d in usage if d["status"] == "indexed" and d["cited_by"] == 0 and d["id"] not in done]


def process_documents(ws: Workspace, document_ids: list[int], *, summarize: Callable, draft: Callable, actor: str,
                      chat_model: str, should_stop: Callable[[], bool] | None = None,
                      progress: Callable[[float, str], None] | None = None,
                      raise_note: Callable | None = None) -> BatchResult:
    """``summarize(document_id) -> SummaryResult``; ``draft(document_id) -> AgentResult``;
    ``raise_note(payload, rationale, citations) -> id | None`` for "needs your judgment" notes."""
    should_stop = should_stop or (lambda: False)
    progress = progress or (lambda f, d: None)
    result = BatchResult()
    with runctx.batch(AGENT_NAME) as run:
        result.batch_id = run["batch_id"]
        conn = ws.connect()
        try:
            names = {r["id"]: (r["original_name"], r["status"]) for r in
                     conn.execute("SELECT id, original_name, status FROM documents")}
        finally:
            conn.close()
        ids = list(dict.fromkeys(int(i) for i in document_ids))
        for extra in ids[MAX_DOCUMENTS:]:
            name = names.get(extra, (f"#{extra}", ""))[0]
            result.outcomes.append(DocOutcome(extra, name, "skipped", message=f"Only {MAX_DOCUMENTS} documents are "
                                              "processed per run; run it again for the rest."))
        ids = ids[:MAX_DOCUMENTS]
        for n, doc_id in enumerate(ids):
            name, status = names.get(doc_id, (f"#{doc_id}", ""))
            if should_stop():
                result.stopped = True
                result.outcomes.extend(DocOutcome(d, names.get(d, (f"#{d}", ""))[0], "stopped",
                                                  message="Stopped before this document.") for d in ids[n:])
                break
            progress(n / max(len(ids), 1), f"Document {n + 1} of {len(ids)}: {name}")
            if status != "indexed":
                result.outcomes.append(DocOutcome(doc_id, name, "skipped", message="Not searchable yet (or not a "
                                                  "document of this client): index it on the Documents tab first."))
                continue
            out = DocOutcome(doc_id, name, "summarized")
            try:
                s = summarize(doc_id)
                if s.status == "summarized":
                    out.doc_type, out.type_check, out.summary = s.doc_type, s.type_check, s.summary
                elif s.status == "error":
                    out.message = f"Summary failed: {s.message}"
                else:
                    out.message = s.message
                is_statement, why = check_statement(ws, doc_id)
                if is_statement:
                    out.status, out.message = "statement", (f"{why}. Statements are not drafted from here: use Bank "
                                                            "Reconciliation → Process end to end, which knows which "
                                                            "lines are already in the books.")
                    result.outcomes.append(out)
                    continue
                d = draft(doc_id)
                if d.status == "proposed":
                    out.status, out.proposal_ids, out.evidence = "entries_proposed", list(d.proposal_ids), d.evidence
                    out.message = d.message
                elif d.status == "declined":
                    # "Summarized" only when the model found nothing to record; drafts refused by the
                    # evidence, duplicate or accounting checks are reported as declined, with the reason.
                    refused = getattr(d, "rejected_drafts", 0) > 0
                    out.status = "summarized" if s.status == "summarized" and not refused else "declined"
                    out.message = d.message
                    # Prefer a clear "needs your judgment" note over silence: drafts the checks refused,
                    # or a document that normally records a transaction but got no entry.
                    why = judgment.explain(d)
                    if raise_note is not None and why and (refused or out.doc_type in judgment.TRANSACTION_TYPES):
                        out.note_proposal_id = raise_note(*judgment.document_note(doc_id, name, out.doc_type, *why))
                else:
                    out.status, out.message = "error", d.message
            except Exception as exc:  # one failing document never stops the others
                out.status, out.message = "error", f"Processing failed: {exc}"
            result.outcomes.append(out)
        progress(1.0, "Done")
        result.message = (f"Processed {len(ids) - result.count('stopped')} document(s): "
                          f"{len(result.entry_proposal_ids)} journal proposal(s) queued for review, "
                          + (f"{len(result.note_proposal_ids)} \"needs your judgment\" note(s), "
                             if result.note_proposal_ids else "")
                          + f"{result.count('statement')} statement(s) to reconcile, "
                          f"{result.count('declined') + result.count('error')} declined or failed"
                          + (", stopped early at your request" if result.stopped else "") + ". Nothing was approved "
                          "or posted.")
        _record(ws, actor, result, chat_model)
    return result


def _record(ws: Workspace, actor: str, result: BatchResult, chat_model: str) -> None:
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "agent.run", f"agent:{AGENT_NAME}", {**runctx.tag(),
                "batch": True,
                "instruction": f"Process {len(result.outcomes)} document(s)",
                "outcome": "proposed" if result.proposal_ids else "completed",
                "message": result.message[:500],
                "proposal_ids": result.proposal_ids,
                "sources": [f"document:{o.document_id}" for o in result.outcomes],
                "source_labels": [o.name for o in result.outcomes][:25],
                "stopped": result.stopped,
                "documents": [{"document_id": o.document_id, "name": o.name[:80], "status": o.status,
                               "doc_type": o.doc_type, "proposal_ids": o.proposal_ids, "message": o.message[:200],
                               "note_proposal_id": o.note_proposal_id}
                              for o in result.outcomes],
                "chat_model": chat_model,
            })
    finally:
        conn.close()

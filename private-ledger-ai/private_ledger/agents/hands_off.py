"""Hands-off preparation: drop documents and a bank statement, get a complete, ordered review package.

One user-triggered run, composed only of existing propose-only agents:

1. **Upload** the files given, through the normal upload path (fingerprinted originals, duplicates
   recognised, each file indexed on its own).
2. **Sort** the client's new documents into statements and everything else (deterministic).
3. **Related documents** (optional): new documents with the same total (an invoice and its
   receipt) are assembled into ONE entry citing all of them (``transaction_assembler``); those
   documents are then not drafted again one by one. A declined assembly changes nothing: its
   documents go through the next step as usual.
4. **Documents first**: the document batch summarizes each one and drafts the entries it clearly
   supports (validator, evidence and duplicate checks). Doing this before the statement means those
   drafts are already waiting when the statement is reconciled, so the duplicate guard sees them.
5. **Statements**: each one is processed end to end against the cash account (matches and splits,
   diagnosis, review notes, entries for missing lines only when the statement was read completely).
6. **Anomaly Review** of the books -> review notes.
7. **Review package**: everything waiting in the Review Queue in a suggested order, with where each
   item came from; the close package (open items, cash position from posted entries, next
   actions) for the period; as tables, one audited Excel workbook and one audited PDF.

What it refuses to do:
* approve, reject, post, record or undo a match, lock a period, or change any posted record (it
  receives only agent and upload functions, which enqueue proposals or store documents);
* guess the cash account: with several cash accounts and none chosen, statements are listed as
  "choose the cash account" and not processed;
* everything its parts refuse: drafting from an incompletely read statement, drafting duplicates or
  weakly evidenced entries, reading another client's documents;
* more than ``document_batch.MAX_DOCUMENTS`` documents or 5 statements in one run.

The user can stop it between documents and between statements; what was queued stays queued.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from private_ledger.agents import close_pack, document_batch, runctx, transaction_assembler
from private_ledger.agents.statement_processor import check_statement
from private_ledger.controls import audit
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace

AGENT_NAME = "hands-off"
MAX_STATEMENTS = 5


@dataclass
class StatementOutcome:
    document_id: int
    name: str
    status: str                 # processed | skipped | stopped | error
    message: str
    proposal_ids: list[int] = field(default_factory=list)
    result: object = None       # statement_processor.ProcessResult, when it ran


@dataclass
class AssemblyOutcome:
    document_ids: list[int]
    names: list[str]
    status: str                 # proposed | declined | refused | error
    message: str
    proposal_ids: list[int] = field(default_factory=list)


@dataclass
class HandsOffResult:
    batch_id: str = ""
    uploads: list = field(default_factory=list)          # ingest results
    upload_errors: list[str] = field(default_factory=list)
    assemblies: list[AssemblyOutcome] = field(default_factory=list)
    documents: object = None                              # document_batch.BatchResult
    statements: list[StatementOutcome] = field(default_factory=list)
    anomaly_ids: list[int] = field(default_factory=list)
    priority: list = field(default_factory=list)
    export: object = None
    export_pdf: object = None
    package: object = None                                # reports.close_package.ClosePackage
    stopped: bool = False
    message: str = ""

    @property
    def proposal_ids(self) -> list[int]:
        docs = self.documents.proposal_ids if self.documents else []
        return ([p for a in self.assemblies for p in a.proposal_ids] + docs
                + [p for s in self.statements for p in s.proposal_ids] + self.anomaly_ids)


def cash_accounts(ws: Workspace) -> list[str]:
    conn = ws.connect()
    try:
        return [r["code"] for r in conn.execute("SELECT code FROM accounts WHERE type = 'asset' AND active = 1 AND "
                                                "(lower(name) LIKE '%cash%' OR lower(name) LIKE '%bank%' OR "
                                                "lower(name) LIKE '%checking%' OR lower(name) LIKE '%operating%') "
                                                "ORDER BY code")]
    finally:
        conn.close()


def prepare_everything(ws: Workspace, *, files: list | None, account: str | None, ingest: Callable,
                       process_documents: Callable, process_statement: Callable, review_anomalies: Callable,
                       export: Callable | None, actor: str, should_stop: Callable[[], bool] | None = None,
                       progress: Callable[[float, str], None] | None = None,
                       assemble: Callable | None = None, export_pdf: Callable | None = None,
                       period: tuple[str, str] | None = None) -> HandsOffResult:
    """``ingest(files) -> [IngestResult]``; ``process_documents(ids) -> BatchResult``;
    ``process_statement(doc_id, account) -> ProcessResult``; ``review_anomalies() -> AnomalyResult``;
    ``export(result) -> SavedExport``; ``assemble(ids) -> AssemblyResult`` (optional)."""
    should_stop = should_stop or (lambda: False)
    progress = progress or (lambda f, d: None)
    res = HandsOffResult()
    with runctx.batch(AGENT_NAME) as run:
        res.batch_id = run["batch_id"]
        if files:
            for i, f in enumerate(files):          # one bad file never stops the others
                progress(0.02 + 0.08 * i / len(files), f"Uploading and indexing file {i + 1} of {len(files)}")
                try:
                    res.uploads.extend(ingest([f]))
                except Exception as exc:
                    res.upload_errors.append(f"{f[1] if isinstance(f, tuple) else f}: could not be read ({exc})")
        new = document_batch.new_document_ids(ws)
        statements, others = [], []
        for doc_id in new:
            (statements if check_statement(ws, doc_id)[0] else others).append(doc_id)
        progress(0.1, f"Found {len(others)} new document(s) and {len(statements)} new statement(s)")
        if assemble is not None and len(others) > 1:
            for group, _total in transaction_assembler.candidate_groups(ws, others):
                if should_stop():
                    res.stopped = True
                    break
                progress(0.12, f"Assembling one entry from {len(group)} related documents")
                try:
                    a = assemble(group)
                    out = AssemblyOutcome(group, list(a.names), a.status, a.message, list(a.proposal_ids))
                except Exception as exc:
                    out = AssemblyOutcome(group, [], "error", f"Assembly failed: {exc}")
                res.assemblies.append(out)
                if out.status == "proposed":           # recorded once: not drafted again one by one
                    others = [d for d in others if d not in group]
        if others and not res.stopped and not should_stop():
            res.documents = process_documents(others)
            res.stopped = res.documents.stopped
        names = _names(ws)
        if not account:
            cash = cash_accounts(ws)
            account = cash[0] if len(cash) == 1 else None
        for n, doc_id in enumerate(statements):
            name = names.get(doc_id, f"#{doc_id}")
            if res.stopped or should_stop():
                res.stopped = True
                res.statements.append(StatementOutcome(doc_id, name, "stopped", "Stopped before this statement."))
                continue
            if n >= MAX_STATEMENTS:
                res.statements.append(StatementOutcome(doc_id, name, "skipped", f"At most {MAX_STATEMENTS} statements "
                                                       "per run; run it again for the rest."))
                continue
            if not account:
                res.statements.append(StatementOutcome(doc_id, name, "skipped", "Choose the cash account this statement "
                                                       "belongs to (this client has several), then run it again."))
                continue
            progress(0.5 + 0.3 * n / max(len(statements), 1), f"Processing statement {name} end to end")
            try:
                pr = process_statement(doc_id, account)
                res.statements.append(StatementOutcome(doc_id, name, "processed" if pr.status == "completed" else "error",
                                                       pr.message, list(pr.proposal_ids), pr))
            except Exception as exc:
                res.statements.append(StatementOutcome(doc_id, name, "error", f"Processing failed: {exc}"))
        if not res.stopped:
            progress(0.85, "Reviewing the books for anomalies")
            res.anomaly_ids = list(review_anomalies().proposal_ids)
        progress(0.95, "Ordering everything waiting for review")
        res.priority = close_pack.review_order(ws)
        from private_ledger.reports import close_package
        start, end = period or close_package.default_period(ws)
        res.package = close_package.build_package(ws, start, end, res.priority)
        docs = res.documents
        assembled = [a for a in res.assemblies if a.status == "proposed"]
        res.message = (f"Hands-off preparation {res.batch_id}: {len(res.uploads)} file(s) uploaded"
                       + (f" ({len(res.upload_errors)} could not be read)" if res.upload_errors else "") + "; "
                       + (f"{len(assembled)} entr{'y' if len(assembled) == 1 else 'ies'} assembled from "
                          f"{sum(len(a.document_ids) for a in assembled)} related documents; " if assembled else "")
                       + f"{len(docs.outcomes) if docs else 0} document(s) processed "
                       f"({len(docs.entry_proposal_ids) if docs else 0} journal proposal(s)"
                       + (f", {len(docs.note_proposal_ids)} judgment note(s)" if docs and docs.note_proposal_ids else "")
                       + "); "
                       f"{sum(s.status == 'processed' for s in res.statements)} statement(s) processed "
                       f"({sum(len(s.proposal_ids) for s in res.statements)} proposal(s)); "
                       f"{len(res.anomaly_ids)} anomaly note(s); {len(res.priority)} item(s) waiting in the "
                       "suggested review order" + (". Stopped early at your request" if res.stopped else "")
                       + ". Nothing was approved, posted or matched.")
        if export is not None:
            res.export = export(res)
        if export_pdf is not None:
            res.export_pdf = export_pdf(res)
        progress(1.0, "Done")
        _record(ws, actor, res)
    return res


def _names(ws: Workspace) -> dict[int, str]:
    conn = ws.connect()
    try:
        return {r["id"]: r["original_name"] for r in conn.execute("SELECT id, original_name FROM documents")}
    finally:
        conn.close()


def _record(ws: Workspace, actor: str, res: HandsOffResult) -> None:
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "agent.run", f"agent:{AGENT_NAME}", {**runctx.tag(),
                "batch": True, "instruction": "Prepare everything: new documents and bank statements",
                "outcome": "proposed" if res.proposal_ids else "completed", "message": res.message[:500],
                "proposal_ids": res.proposal_ids, "stopped": res.stopped,
                "sources": [f"document:{o.document_id}" for o in (res.documents.outcomes if res.documents else [])]
                + [f"document:{s.document_id}" for s in res.statements],
                "uploads": [getattr(u, "name", "") for u in res.uploads][:50], "upload_errors": res.upload_errors[:50],
                "assemblies": [{"document_ids": a.document_ids, "status": a.status, "proposal_ids": a.proposal_ids}
                               for a in res.assemblies],
                "statements": [{"document_id": s.document_id, "name": s.name, "status": s.status,
                                "proposal_ids": s.proposal_ids} for s in res.statements],
                "export": getattr(res.export, "saved", None) and res.export.saved.name,
                "export_pdf": getattr(res.export_pdf, "saved", None) and res.export_pdf.saved.name,
                "period": [res.package.start, res.package.end] if res.package else None,
                "readiness": getattr(getattr(res.package, "readiness", None), "label", ""), "exceptions": []})
    finally:
        conn.close()

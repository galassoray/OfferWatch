"""Wiring: one object that owns settings, the workspace manager and model clients.

UI handlers call these methods with an explicit client id on every request.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from private_ledger.agents import (alternatives, anomaly_reviewer, close_pack, document_batch, document_summarizer,
                                   exception_drafter, hands_off, investigator, journal_drafter, month_end, period_close,
                                   reconciliation_matcher, runctx, statement_processor, transaction_assembler)
from private_ledger.agents import proposals as agent_proposals
from private_ledger.config import Settings
from private_ledger.controls import audit, review_notes
from private_ledger.ingest import pipeline
from private_ledger.llm.ollama import OllamaClient, OllamaError
from private_ledger.privacy import GUARD, blocked_attempts
from private_ledger.rag import answer as rag_answer
from private_ledger.rag.embedder import Embedder, OllamaEmbedder
from private_ledger.rag.vectorstore import ClientVectorStore
from private_ledger.workspaces import Workspace, WorkspaceManager, local_user


@dataclass
class SystemStatus:
    ollama_ok: bool
    ollama_version: str
    chat_model_ok: bool
    embed_model_ok: bool
    message: str


class Services:
    def __init__(self, settings: Settings, embedder: Embedder | None = None, chat_fn=None, complete_fn=None):
        self.settings = settings
        self.workspaces = WorkspaceManager(settings)
        self.ollama = OllamaClient(settings.ollama_url, settings.request_timeout_s, settings.allow_remote_ollama)
        self.embedder: Embedder = embedder or OllamaEmbedder(self.ollama, settings.embed_model)
        self._chat_fn = chat_fn or (lambda messages: self.ollama.chat_stream(settings.chat_model, messages))
        self._complete_fn = complete_fn or (
            lambda messages, schema: self.ollama.complete_json(settings.chat_model, messages, schema))
        self._stores: dict[str, ClientVectorStore] = {}
        self._lock = threading.Lock()
        self.actor = local_user()

    # ----------------------------------------------------------- workspaces
    def workspace(self, client_id: str | None) -> Workspace:
        if not client_id:
            raise ValueError("Select or create a client first.")
        return self.workspaces.get(client_id)

    # ------------------------------------------------------- archive / restore (never deletes anything)
    def release(self, ws: Workspace) -> None:
        """Forget cached handles on a client's folder (its search index) before the folder is moved."""
        from private_ledger.rag import vectorstore
        with self._lock:
            self._stores.pop(ws.id, None)
        vectorstore.release(ws.vectors_dir)

    def archive_client(self, client_id: str, confirm_name: str):
        """Move a client to the archive (private_ledger/archive.py). Raises ArchiveError, changing nothing."""
        from private_ledger import archive
        runctx.request_stop(client_id)          # an automated run of this client stops after its current item
        try:
            return archive.archive_client(self.workspaces, client_id, confirm_name, self.actor, release=self.release)
        finally:
            runctx.clear_stop(client_id)

    def restore_client(self, client_id: str):
        from private_ledger import archive
        return archive.restore_client(self.workspaces, client_id, self.actor, release=self.release)

    def archived_clients(self):
        from private_ledger import archive
        return archive.list_archived(self.workspaces)

    def store(self, ws: Workspace) -> ClientVectorStore:
        with self._lock:
            if ws.id not in self._stores:
                self._stores[ws.id] = ClientVectorStore(ws.vectors_dir, ws.id, self.embedder.model_id)
            return self._stores[ws.id]

    # ------------------------------------------------------------- documents
    def ingest(self, client_id: str, files: list[tuple[Path, str]]) -> list[pipeline.IngestResult]:
        ws = self.workspace(client_id)
        store = self.store(ws)
        return [
            pipeline.ingest_file(ws, path, name, settings=self.settings, embedder=self.embedder,
                                 store=store, actor=self.actor)
            for path, name in files
        ]

    def index_pending(self, client_id: str) -> list[pipeline.IngestResult]:
        ws = self.workspace(client_id)
        return pipeline.index_pending(ws, embedder=self.embedder, store=self.store(ws), actor=self.actor)

    def rebuild_index(self, client_id: str) -> list[pipeline.IngestResult]:
        ws = self.workspace(client_id)
        return pipeline.rebuild_index(ws, embedder=self.embedder, store=self.store(ws), actor=self.actor)

    # ------------------------------------------------------------------ chat
    def ask(self, client_id: str, question: str, history: list[dict] | None = None):
        ws = self.workspace(client_id)
        return rag_answer.answer_stream(
            ws, question, store=self.store(ws), embedder=self.embedder, chat=self._chat_fn,
            chat_model=self.settings.chat_model, k=self.settings.top_k, actor=self.actor, history=history,
        )

    # ---------------------------------------------------------------- agents
    def draft_entry(self, client_id: str, instruction: str, *, document_id: int | None = None,
                    statement_line: dict | None = None) -> journal_drafter.AgentResult:
        """Run the journal-drafter agent (search, one document, or one statement line). It can only
        queue proposals for human review."""
        ws = self.workspace(client_id)
        return journal_drafter.run_journal_drafter(
            ws, instruction, store=self.store(ws), embedder=self.embedder, complete=self._complete_fn,
            chat_model=self.settings.chat_model, k=self.settings.top_k, actor=self.actor,
            document_id=document_id, statement_line=statement_line,
        )

    def assemble_entry(self, client_id: str, document_ids: list[int], instruction: str = "",
                       raise_note: bool = True) -> transaction_assembler.AssemblyResult:
        """One journal entry proposal from 2-4 documents about the same transaction (every document
        cited, every amount checked). A decline can raise a "needs your judgment" review note."""
        ws = self.workspace(client_id)
        return transaction_assembler.assemble_entry(
            ws, document_ids, complete=self._complete_fn, chat_model=self.settings.chat_model, actor=self.actor,
            instruction=instruction,
            raise_note=self._note_raiser(ws, transaction_assembler.AGENT_NAME) if raise_note else None)

    def suggest_exception_entries(self, client_id: str, exceptions: list[dict], account: str):
        """Draft one journal proposal per statement exception that is missing from the books (each
        through the journal drafter's statement-line mode). Never records a match or posts."""
        ws = self.workspace(client_id)

        def draft(line: dict, instruction: str):
            return journal_drafter.run_journal_drafter(
                ws, instruction, store=self.store(ws), embedder=self.embedder, complete=self._complete_fn,
                chat_model=self.settings.chat_model, k=self.settings.top_k, actor=self.actor, statement_line=line)

        return exception_drafter.suggest_entries_for_exceptions(ws, exceptions, account, draft=draft, actor=self.actor,
                                                                chat_model=self.settings.chat_model)

    def review_anomalies(self, client_id: str, date_from: str | None = None, date_to: str | None = None):
        """Run the anomaly reviewer. It only queues review notes (and reversals of exact duplicates)."""
        return anomaly_reviewer.run_anomaly_review(self.workspace(client_id), actor=self.actor,
                                                   date_from=date_from, date_to=date_to)

    def investigate(self, client_id: str, account: str, start: str | None = None, end: str | None = None, *,
                    amount=None, document_id: int | None = None, line_ref: str | None = None, record: bool = True):
        """Investigate a difference on one account of THIS client (read-only; at most one review note,
        never raised twice for the same finding)."""
        return investigator.investigate(self.workspace(client_id), account, start or None, end or None,
                                        amount=amount, document_id=document_id, line_ref=line_ref,
                                        actor=self.actor, record=record)

    def summarize_document(self, client_id: str, document_id: int):
        """Summarize and classify one document (verified citations and facts; audit note only)."""
        return document_summarizer.run_document_summarizer(self.workspace(client_id), int(document_id),
                                                           complete=self._complete_fn,
                                                           chat_model=self.settings.chat_model, actor=self.actor)

    def month_end_checklist(self, client_id: str, month: str):
        return month_end.run_month_end(self.workspace(client_id), month, actor=self.actor)

    def month_end_notes(self, client_id: str, checklist) -> list[int]:
        return month_end.queue_notes_for_open_items(self.workspace(client_id), checklist, actor=self.actor)

    # --------------------------------------------------- automated runs (propose-only)
    def stop_automation(self, client_id: str) -> None:
        """Ask this client's running automated run to stop after its current item."""
        runctx.request_stop(client_id)

    def process_documents(self, client_id: str, document_ids: list[int] | None = None, progress=None):
        """Summarize each document and draft the entries it supports (None = every new document)."""
        ws = self.workspace(client_id)
        if not runctx.tag():          # a new top-level run clears an old stop; a nested one keeps it
            runctx.clear_stop(client_id)
        ids = document_batch.new_document_ids(ws) if document_ids is None else list(document_ids)
        return document_batch.process_documents(
            ws, ids, summarize=lambda d: self.summarize_document(client_id, d),
            draft=lambda d: self.draft_entry(client_id, "", document_id=d), actor=self.actor,
            chat_model=self.settings.chat_model, should_stop=lambda: runctx.stop_requested(client_id),
            progress=progress, raise_note=self._note_raiser(ws, document_batch.AGENT_NAME),
            sketch=lambda d: alternatives.sketch_for_document(ws, d, self.actor))

    def prepare_everything(self, client_id: str, files: list | None = None, account: str | None = None,
                           progress=None, assemble: bool = True):
        """Hands-off preparation: upload, documents, statements, anomaly review, review package.
        Everything it produces is a proposal for human review (or an audited report)."""
        runctx.clear_stop(client_id)
        return self._hands_off(client_id, files, account, progress, assemble)

    def _hands_off(self, client_id: str, files, account, progress, assemble: bool, period=None, exports=True):
        from private_ledger.reports import preparation

        ws = self.workspace(client_id)
        dl = self.settings.upload_tmp_dir / "reports"
        return hands_off.prepare_everything(
            ws, files=files, account=account, ingest=lambda fs: self.ingest(client_id, fs),
            process_documents=lambda ids: self.process_documents(client_id, ids, progress=progress),
            process_statement=lambda d, a: self.process_statement(client_id, d, a, progress=progress),
            review_anomalies=lambda: self.review_anomalies(client_id, *(period or (None, None))),
            export=(lambda res: preparation.export_workbook(ws, res, self.actor, dl, audit.utc_now())) if exports else None,
            export_pdf=(lambda res: preparation.export_pdf(ws, res, self.actor, dl, audit.utc_now()))
            if exports else None,
            actor=self.actor, should_stop=lambda: runctx.stop_requested(client_id), progress=progress,
            assemble=(lambda ids: self.assemble_entry(client_id, ids, raise_note=False)) if assemble else None,
            period=period)

    def prepare_period_close(self, client_id: str, start: str, end: str, files: list | None = None,
                             account: str | None = None, assemble: bool = True, progress=None):
        """Prepare period close for ``start``..``end``: hands-off preparation for the range, a checklist
        per month, reconciliation workpapers, the close package, one audited Excel workbook and PDF. Only
        proposals and audited reports."""
        from private_ledger.reports import period_close as period_report
        from private_ledger.reports import reconciliation as recon_report

        ws = self.workspace(client_id)
        runctx.clear_stop(client_id)
        dl = self.settings.upload_tmp_dir / "reports"
        return period_close.prepare_period_close(
            ws, start, end, files=files, account=account,
            prepare=lambda fs, a, period, prog: self._hands_off(client_id, fs, a, prog, assemble, period,
                                                                exports=False),
            checklist_notes=lambda cl: self.month_end_notes(client_id, cl),
            workpaper=lambda recon: recon_report.export_pdf(ws, recon, self.actor, dl),
            export=lambda r: period_report.export_workbook(ws, r, self.actor, dl, audit.utc_now()),
            export_pdf=lambda r: period_report.export_pdf(ws, r, self.actor, dl, audit.utc_now()),
            actor=self.actor, should_stop=lambda: runctx.stop_requested(client_id), progress=progress,
            reprocess=lambda d, a: self.process_statement(client_id, d, a, progress=progress))

    def prepare_month_end_pack(self, client_id: str, month: str, raise_checklist_notes: bool = True, progress=None):
        """Anomaly notes, checklist (and notes for items needing attention), unmatched lines, review
        order, and one audited Excel workbook and PDF. Only review notes are queued."""
        from private_ledger.reports import month_end as month_end_report

        ws = self.workspace(client_id)
        dl = self.settings.upload_tmp_dir / "reports"
        return close_pack.prepare_pack(
            ws, month, review_anomalies=lambda f, t: self.review_anomalies(client_id, f, t),
            checklist_notes=(lambda cl: self.month_end_notes(client_id, cl)) if raise_checklist_notes else None,
            export=lambda pack: month_end_report.export_pack_workbook(ws, pack, self.actor, dl, audit.utc_now()),
            export_pdf=lambda pack: month_end_report.export_pack_pdf(ws, pack, self.actor, dl, audit.utc_now()),
            actor=self.actor, progress=progress)

    def process_statement(self, client_id: str, document_id: int, account: str, progress=None):
        """End-to-end: check, extract and match, diagnose, draft missing entries (only when the extraction
        is proven complete), report. Everything it produces is a proposal for human review."""
        ws = self.workspace(client_id)
        return statement_processor.process_statement(
            ws, int(document_id), account,
            reconcile=lambda d, a: self.reconcile(client_id, d, a),
            suggest=lambda ex, a: self.suggest_exception_entries(client_id, ex, a),
            raise_note=self._note_raiser(ws, statement_processor.AGENT_NAME),
            actor=self.actor, chat_model=self.settings.chat_model, progress=progress,
            sketch=lambda line, a: alternatives.sketch_for_statement_line(ws, line, a, self.actor))

    @staticmethod
    def _note_raiser(ws, agent_name: str):
        """Queue a review note unless the same finding is already waiting or was acknowledged."""
        def raise_note(payload: dict, rationale: str, citations: list | None = None) -> int | None:
            conn = ws.connect()
            try:
                if review_notes.fingerprint(payload) in review_notes.raised_findings(conn):
                    return None
            finally:
                conn.close()
            return agent_proposals.submit_review_note(ws, agent_name, payload, rationale, citations or [])
        return raise_note

    def reconcile(self, client_id: str, document_id: int, account: str) -> reconciliation_matcher.ReconResult:
        """Run the reconciliation-matcher agent. It can only queue bank_match proposals."""
        ws = self.workspace(client_id)
        return reconciliation_matcher.run_reconciliation_matcher(
            ws, int(document_id), account, complete=self._complete_fn,
            chat_model=self.settings.chat_model, actor=self.actor,
        )

    def cash_accounts(self, client_id: str) -> list[tuple[str, str]]:
        conn = self.workspace(client_id).connect()
        try:
            return [(f"{r['code']} - {r['name']}", r["code"]) for r in
                    conn.execute("SELECT code, name FROM accounts WHERE type = 'asset' AND active = 1 ORDER BY code")]
        finally:
            conn.close()

    # ---------------------------------------------------------------- status
    def system_status(self) -> SystemStatus:
        try:
            version = self.ollama.version()
            models = self.ollama.installed_models()
        except OllamaError as exc:
            return SystemStatus(False, "", False, False, str(exc))

        def has(model: str) -> bool:
            wanted = model if ":" in model else f"{model}:latest"
            return wanted in models or model in models

        chat_ok, embed_ok = has(self.settings.chat_model), has(self.settings.embed_model)
        missing = [m for m, ok in ((self.settings.chat_model, chat_ok), (self.settings.embed_model, embed_ok)) if not ok]
        msg = "Ready." if not missing else "Missing models: " + ", ".join(f"`ollama pull {m}`" for m in missing)
        return SystemStatus(True, version, chat_ok, embed_ok, msg)

    @staticmethod
    def guard_status() -> tuple[bool, list[str]]:
        return GUARD.installed, blocked_attempts()

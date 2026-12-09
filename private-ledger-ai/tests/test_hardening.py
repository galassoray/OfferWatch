"""Robustness guardrails: plain-language errors, client-scoped selections, size limits, and an
audit event plus an explanation for every declined or failed agent run."""

import errno
import inspect
import json
import sqlite3

import gradio as gr
import pytest

from conftest import FakeChat, FakeEmbedder, make_pdf
from private_ledger.agents import anomaly_reviewer, month_end, reconciliation_matcher
from private_ledger.controls import audit
from private_ledger.ingest import pipeline
from private_ledger.services import Services
from private_ledger.ui import components as ui
from private_ledger.ui import errors
from private_ledger.ui import queries as q


# ----------------------------------------------------------------------- errors on screen
@pytest.mark.parametrize("exc, words", [
    (sqlite3.OperationalError("database is locked"), "still saving"),
    (sqlite3.IntegrityError("posted entries are immutable"), "safety rule"),
    (RuntimeError("Cannot reach Ollama at http://127.0.0.1:11434"), "Start 'Ollama'"),
    (OSError(errno.ENOSPC, "No space left on device"), "disk is full"),
    (PermissionError("in use"), "another program"),
    (ValueError("odd"), "unexpected problem"),
    (KeyError("payload"), "unexpected problem"),
    (sqlite3.DatabaseError("file is not a database"), "Run the installation check"),
])
def test_errors_are_explained_in_plain_words(exc, words):
    text = errors.explain(exc)
    assert words in text
    # A bookkeeper never sees a Python class name, a module name or raw internals.
    for leak in ("ValueError", "KeyError", "Error:", "Traceback", "private_ledger", "sqlite3", "payload"):
        assert leak not in text, leak


def test_guarded_handlers_explain_log_and_keep_their_signature(tmp_path):
    errors.set_log_dir(tmp_path / "logs")

    @errors.guarded("doing the thing")
    def handler(cid, evt: gr.SelectData, progress=gr.Progress()):
        raise RuntimeError("boom")

    @errors.guarded("streaming")
    def gen(cid):
        yield 1
        raise sqlite3.OperationalError("database is locked")

    assert list(inspect.signature(handler).parameters) == ["cid", "evt", "progress"]
    with pytest.raises(gr.Error) as info:
        handler("c", None)
    text = str(info.value)
    assert "Something went wrong while doing the thing" in text and "Nothing was half-saved" in text
    (log,) = list((tmp_path / "logs").glob("error-*.txt"))
    assert "boom" in log.read_text(encoding="utf-8") and str(log) in text
    g = gen("c")
    assert next(g) == 1
    with pytest.raises(gr.Error, match="still saving"):
        next(g)

    @errors.guarded("x")
    def friendly():
        raise gr.Error("already a clear message")

    with pytest.raises(gr.Error, match="already a clear message"):
        friendly()


def test_selections_never_cross_clients():
    picked = ui.tag_for("client-a", 5)
    assert ui.owned_by("client-a", picked) == 5
    assert ui.owned_by("client-b", picked) is None and ui.owned_by(None, picked) is None
    assert ui.owned_by("client-a", 5) is None and ui.tag_for("client-a", None) is None


def test_next_step_is_a_single_action():
    d = q.Dashboard("Co")
    assert q.next_step(d)[3] == "docs"
    d.docs_total, d.pending = 2, 3
    assert q.next_step(d)[:1] == ("3 proposals waiting for your review",) and q.next_step(d)[3] == "review"
    d.pending, d.posted_entries = 0, 0
    assert q.next_step(d)[3] == "journal"
    d.posted_entries = 4
    assert q.next_step(d)[3] == "recon"
    d.audit_ok = False
    assert q.next_step(d)[3] == "audit"


# ------------------------------------------------------------------------------ size limits
def test_overly_long_documents_are_refused_with_advice(services, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "MAX_SECTIONS", 2)
    ws = services.workspaces.create("Long Co")
    long = tmp_path / "long.txt"
    long.write_text("\n\n".join(f"Paragraph {i} " + "word " * 300 for i in range(20)), encoding="utf-8")
    (res,) = services.ingest(ws.id, [(long, long.name)])
    assert res.status == "failed" and "too long" in res.message and "Split it" in res.message


def test_long_pdf_statements_are_read_partly_and_never_counted_complete(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(reconciliation_matcher, "MAX_STATEMENT_SECTIONS", 1)
    reply = {"lines": [{"date": "2026-03-31", "description": "Interest", "amount": "1.25", "source": "S1"}],
             "opening_balance": "100.00", "closing_balance": "101.25"}
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: json.dumps(reply))
    ws = svc.workspaces.create("PDF Co")
    pdf = make_pdf(tmp_path / "s.pdf", ["Statement period March 2026 Opening balance 100.00\nMarch 31 2026 Interest 1.25",
                                        "Closing balance 101.25"])
    doc = svc.ingest(ws.id, [(pdf, pdf.name)])[0].document_id
    r = svc.reconcile(ws.id, doc, "1000")
    assert r.status == "completed" and not r.complete_verified
    assert r.completeness.startswith("WARNING: only the first 1 of 2 sections were read")


def test_duplicate_scan_stays_fast_on_large_books(services):
    import time
    ws = services.workspaces.create("Big Co")
    conn = ws.connect()
    from private_ledger.controls import review_queue
    for i in range(150):
        payload = {"date": "2026-03-15", "memo": f"Sale {i}", "lines": [
            {"account": "1000", "debit": f"{100 + i}.00"}, {"account": "4000", "credit": f"{100 + i}.00"}]}
        review_queue.approve(conn, review_queue.enqueue(conn, source="user:JD", kind="journal_entry",
                                                        payload=payload), "RG")
    start = time.perf_counter()
    found = anomaly_reviewer.find_anomalies(conn, today="2026-12-07")
    assert time.perf_counter() - start < 5
    assert not [f for f in found if f.rule == "duplicate_entries"]


# ---------------------------------------------------- every decline or failure is audited
def last_run(ws, agent):
    conn = ws.connect()
    try:
        row = conn.execute("SELECT details FROM audit_log WHERE action = 'agent.run' AND target = ? "
                           "ORDER BY seq DESC LIMIT 1", (f"agent:{agent}",)).fetchone()
        return json.loads(row["details"]) if row else None
    finally:
        conn.close()


def test_declined_and_failed_agent_runs_are_always_recorded(settings, tmp_path, monkeypatch):
    def broken_model(messages, schema):
        raise RuntimeError("Cannot reach Ollama")

    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=broken_model)
    ws = svc.workspaces.create("Fail Co")
    pdf = make_pdf(tmp_path / "s.pdf", ["Statement period March 2026\nMarch 28 2026 Monthly service fee 25.00"])
    doc = svc.ingest(ws.id, [(pdf, pdf.name)])[0].document_id

    r = svc.draft_entry(ws.id, "fee")                           # too short to act on
    assert r.status == "declined" and last_run(ws, "journal-drafter")["outcome"] == "declined"
    r = svc.draft_entry(ws.id, "Record the March monthly service fee")
    run = last_run(ws, "journal-drafter")
    # The message is plain language with the next step; the raw cause is kept separately for support.
    assert r.status == "error" and "Start 'Ollama'" in r.message and "RuntimeError" not in r.message
    assert "Start 'Ollama'" in run["message"] and "Cannot reach Ollama" in run["technical"]
    rr = svc.reconcile(ws.id, doc, "1000")
    assert rr.status == "error" and last_run(ws, "reconciliation-matcher")["outcome"] == "error"
    sm = svc.summarize_document(ws.id, doc)
    assert sm.status == "error" and last_run(ws, "document-summarizer")["outcome"] == "error"
    pr = svc.process_statement(ws.id, doc, "1000")
    assert pr.status in ("error", "refused") and last_run(ws, "statement-processor")["outcome"] == pr.status

    monkeypatch.setattr(anomaly_reviewer, "find_anomalies", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    an = svc.review_anomalies(ws.id)
    assert an.status == "error" and last_run(ws, "anomaly-reviewer")["outcome"] == "error"
    monkeypatch.setattr(month_end, "build_checklist", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("bad month")))
    with pytest.raises(RuntimeError):
        svc.month_end_checklist(ws.id, "2026-03")
    assert "bad month" in last_run(ws, "month-end-checklist")["message"]
    assert audit.verify_chain(ws.connect()).ok


def test_the_will_and_will_not_summary_is_shown_in_the_app():
    text = ui.what_it_does()
    assert text.startswith("# What Private Ledger AI will and will not do")
    for point in ("Post, approve, match or change anything on its own", "Keep everything on this computer",
                  "Back up automatically", "verify.bat"):
        assert point in text

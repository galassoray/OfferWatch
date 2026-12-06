"""Anomaly reviewer, document summarizer and month-end checklist: propose-only, cited, audited."""

import json
import sqlite3

import pytest

from conftest import FakeChat, FakeEmbedder
from private_ledger import practice
from private_ledger.agents import anomaly_reviewer, document_summarizer, month_end
from private_ledger.controls import audit, ledger, period, reconciliation, review_queue
from private_ledger.controls.review_notes import NoteContext, validate_review_note
from private_ledger.reports import month_end as month_end_report
from private_ledger.services import Services

INVOICE = ("INVOICE 2041\nAcme Plumbing LLC bills Smith Co\nInvoice date: April 3, 2026\n"
           "Pipe repair services 1,000.00\nSales tax 8% 80.00\nTotal due 1,080.00\n")


class ScriptedLLM:
    def __init__(self, *replies):
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        self.calls = []

    def __call__(self, messages, schema):
        self.calls.append((messages, schema))
        return self.replies[min(len(self.calls), len(self.replies)) - 1]


def post(conn, day, memo, lines, who="JD"):
    payload = {"date": day, "memo": memo, "lines": [{"account": a, **({"debit": d} if d else {"credit": c})}
                                                    for a, d, c in lines]}
    d = review_queue.approve(conn, review_queue.enqueue(conn, source=f"user:{who}", kind="journal_entry",
                                                        payload=payload), "RG")
    assert d.status == "approved", d.validation
    return d.journal_entry_id


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("journal_entries", "journal_lines", "bank_matches", "bank_match_groups", "bank_match_voids")}


@pytest.fixture
def svc(settings):
    return Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=ScriptedLLM("{}"))


@pytest.fixture
def books(svc):
    ws = svc.workspaces.create("Anomaly Co")
    conn = ws.connect()
    period.set_period_lock(conn, "2026-03-31", "RG", "March closed")
    period.set_period_lock(conn, None, "RG", "reopen for a late invoice")
    ids = {
        "rent": post(conn, "2026-03-02", "March rent", [("6200", "2000.00", None), ("1000", None, "2000.00")]),
        "fee": post(conn, "2026-04-03", "Bank fee", [("6100", "25.00", None), ("1000", None, "25.00")]),
        "fee_copy": post(conn, "2026-04-03", "Bank fee", [("6100", "25.00", None), ("1000", None, "25.00")]),
        "owner": post(conn, "2026-04-05", "Owner contribution", [("1000", "5000.00", None), ("3000", None, "5000.00")]),
        "misc": post(conn, "2026-04-06", "Unknown card charge", [("6900", "42.00", None), ("1000", None, "42.00")]),
        "odd": post(conn, "2026-04-07", "Sales adjustment", [("4000", "100.00", None), ("1100", None, "100.00")]),
        "future": post(conn, "2027-01-15", "Prepaid insurance", [("6000", "300.00", None), ("1000", None, "300.00")]),
    }
    return ws, conn, ids


# ------------------------------------------------------------------------ anomaly reviewer
def test_anomaly_review_raises_notes_and_a_reversal_but_changes_nothing(svc, books, monkeypatch):
    ws, conn, ids = books

    def forbidden(*a, **k):
        raise AssertionError("agent reached a decision, posting or matching writer")

    for target, name in ((review_queue, "approve"), (review_queue, "reject"), (review_queue, "approve_batch"),
                         (ledger, "_post_approved_entry"), (reconciliation, "_record_approved_match"),
                         (reconciliation, "_record_approved_group"), (reconciliation, "_record_approved_unmatch")):
        monkeypatch.setattr(target, name, forbidden)
    before = counts(conn)
    r = anomaly_reviewer.run_anomaly_review(ws, actor="RG", today="2026-12-06")
    assert counts(conn) == before and r.status == "proposed"
    rules = {f.rule for f in r.findings}
    assert {"duplicate_entries", "reopened_period", "negative_cash", "suspense_account", "missing_support",
            "round_amount", "unusual_direction", "future_dated"} <= rules
    dup = next(f for f in r.findings if f.rule == "duplicate_entries")
    assert dup.entry_ids == [ids["fee"], ids["fee_copy"]] and dup.exact and dup.severity == "high"
    notes = [p for p in review_queue.list_proposals(conn) if p["kind"] == "review_note"]
    assert len(notes) == len(r.findings) and all(p["source"] == "agent:anomaly-reviewer" for p in notes)
    reversal = review_queue.get_proposal(conn, dup.correction_id)
    assert reversal["kind"] == "journal_entry" and reversal["status"] == "pending"
    cite = json.loads(reversal["citations"])[0]
    assert cite["type"] == "reversal_of" and cite["journal_entry_id"] == ids["fee_copy"]
    neg = next(f for f in r.findings if f.rule == "negative_cash")
    assert neg.period == "2026-03" and "1000" in neg.title
    reopened = next(f for f in r.findings if f.rule == "reopened_period")
    assert reopened.entry_ids == [ids["rent"]]
    run = audit.recent(conn, 1)[0]
    assert run["action"] == "agent.run" and run["target"] == "agent:anomaly-reviewer"
    assert json.loads(run["details"])["proposal_ids"] == r.proposal_ids


def test_findings_are_not_raised_twice_and_dismissed_ones_can_return(svc, books):
    ws, conn, _ = books
    first = anomaly_reviewer.run_anomaly_review(ws, actor="RG", today="2026-12-06")
    again = anomaly_reviewer.run_anomaly_review(ws, actor="RG", today="2026-12-06")
    assert again.proposal_ids == [] and all(f.status == "already_raised" for f in again.findings)
    note = next(f for f in first.findings if f.rule == "future_dated").proposal_id
    review_queue.reject(conn, note, "RG", "insurance was prepaid on purpose")
    third = anomaly_reviewer.run_anomaly_review(ws, actor="RG", today="2026-12-06")
    assert [f.rule for f in third.findings if f.status == "queued"] == ["future_dated"]


def test_review_notes_never_change_the_books_and_cannot_post_or_match(svc, books):
    ws, conn, ids = books
    r = anomaly_reviewer.run_anomaly_review(ws, actor="RG", today="2026-12-06")
    note = next(f for f in r.findings if f.rule == "suspense_account").proposal_id
    before = counts(conn)
    d = review_queue.approve(conn, note, "RG", "reclassified separately")
    assert d.status == "approved" and d.note_acknowledged and counts(conn) == before
    assert audit.recent(conn, 1)[0]["action"] == "review_note.acknowledged"
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO journal_entries (proposal_id, entry_date, status) VALUES (?, '2026-04-30', 'staging')",
                     (note,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO bank_match_voids (proposal_id, bank_match_id, reason, voided_by, voided_at) "
                     "VALUES (?, 1, 'some reason', 'X', 't')", (note,))
    # The proposed reversal goes through the normal gate: posts once, a second reversal is refused.
    dup = next(f for f in r.findings if f.rule == "duplicate_entries")
    assert review_queue.approve(conn, dup.correction_id, "RG").status == "approved"
    again = review_queue.enqueue(conn, source="user:JD", kind="journal_entry",
                                 payload=json.loads(review_queue.get_proposal(conn, dup.correction_id)["payload"]),
                                 citations=json.loads(review_queue.get_proposal(conn, dup.correction_id)["citations"]))
    blocked = review_queue.approve(conn, again, "RG")
    assert blocked.status == "pending" and blocked.validation.errors[0]["code"] == "already_reversed"


@pytest.mark.parametrize("payload, code", [
    ({"title": "x", "severity": "high", "finding": "a long enough finding"}, "title"),
    ({"title": "Title", "severity": "urgent", "finding": "a long enough finding"}, "severity"),
    ({"title": "Title", "severity": "low", "finding": "short"}, "finding"),
    ({"title": "Title", "severity": "low", "finding": "a long enough finding", "entry_ids": [999]}, "entry_unknown"),
    ({"title": "Title", "severity": "low", "finding": "a long enough finding", "post": True}, "unknown_field"),
])
def test_review_note_validator(payload, code):
    v = validate_review_note(payload, NoteContext(frozenset({1}), frozenset()))
    assert not v.ok and code in {e["code"] for e in v.errors}


# --------------------------------------------------------------------- document summarizer
SUMMARY = {"doc_type": "invoice", "summary": "Invoice 2041 from Acme Plumbing bills Smith Co a total of 1,080.00 [S1].",
           "facts": [{"label": "Total due", "value": "1,080.00", "source": "S1"},
                     {"label": "Invoice date", "value": "April 3, 2026", "source": "S1"},
                     {"label": "Discount", "value": "99.00", "source": "S1"},
                     {"label": "Customer", "value": "Smith Co", "source": "S7"}]}


@pytest.fixture
def doc(settings, tmp_path):
    def _build(*replies, name="Summ Co"):
        llm = ScriptedLLM(*replies)
        s = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)
        ws = s.workspaces.create(name)
        path = tmp_path / "invoice_2041.txt"
        path.write_text(INVOICE, encoding="utf-8")
        return s, ws, llm, s.ingest(ws.id, [(path, path.name)])[0].document_id
    return _build


def test_summary_is_cited_facts_are_verified_and_nothing_is_proposed(doc):
    s, ws, llm, doc_id = doc(SUMMARY)
    r = s.summarize_document(ws.id, doc_id)
    assert r.status == "summarized" and r.doc_type == "invoice" and r.type_check == "confirmed"
    assert [f["label"] for f in r.facts] == ["Total due", "Invoice date"] and r.dropped_facts == 2
    conn = ws.connect()
    assert review_queue.list_proposals(conn, None) == [] and counts(conn)["journal_entries"] == 0
    stored = document_summarizer.latest_summaries(ws)[doc_id]
    assert stored["doc_type"] == "invoice" and stored["facts"][0]["value"] == "1,080.00"
    actions = [e["action"] for e in audit.recent(conn, 2)]
    assert actions == ["agent.run", "document.summarized"]
    assert "untrusted" in llm.calls[0][0][0]["content"]


def test_uncited_summary_is_retried_then_declined_and_type_disagreement_is_flagged(doc):
    s, ws, llm, doc_id = doc({**SUMMARY, "summary": "An invoice."})
    r = s.summarize_document(ws.id, doc_id)
    assert r.status == "declined" and "does not cite" in r.message and len(llm.calls) == 2
    assert document_summarizer.latest_summaries(ws) == {}
    s2, ws2, _, doc2 = doc({**SUMMARY, "doc_type": "receipt"}, name="Other Co")
    r2 = s2.summarize_document(ws2.id, doc2)
    assert r2.status == "summarized" and r2.type_check == "uncertain (the text suggests invoice (sales))"


def test_summarizer_cannot_read_another_clients_document(doc):
    s, ws, llm, doc_id = doc(SUMMARY)
    other = s.workspaces.create("Empty Co")
    r = s.summarize_document(other.id, doc_id)
    assert r.status == "declined" and "not an indexed document" in r.message and llm.calls == []


# ------------------------------------------------------------------------ month-end checklist
def test_month_end_checklist_lists_open_items_and_only_queues_notes(svc, tmp_path):
    res = practice.create_practice_workspace(svc, "RG")
    ws = svc.workspace(res.client_id)
    conn = ws.connect()
    cl = svc.month_end_checklist(ws.id, "2026-03")
    status = {i.key: i.status for i in cl.items}
    assert status["queue"] == "open" and status["lock"] == "open" and status["anomaly"] == "open"
    assert "recon:1000" not in status                          # nothing posted yet, so no cash activity
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    cl = svc.month_end_checklist(ws.id, "2026-03")
    status = {i.key: i for i in cl.items}
    assert status["queue"].status == "done" and status["recon:1000"].status == "open"
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    svc.reconcile(ws.id, doc, "1000")
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    cl = svc.month_end_checklist(ws.id, "2026-03")
    recon = next(i for i in cl.items if i.key == "recon:1000")
    assert recon.status == "attention" and "1 exception(s) still open" in recon.detail     # interest earned
    before = counts(conn)
    ids = svc.month_end_notes(ws.id, cl)
    assert ids and all(review_queue.get_proposal(conn, i)["kind"] == "review_note" for i in ids)
    assert svc.month_end_notes(ws.id, cl) == [] and counts(conn) == before
    out = month_end_report.export_csv(ws, cl, "RG", tmp_path, audit.utc_now())
    assert "Needs attention" in out.saved.read_text(encoding="utf-8-sig")
    assert audit.recent(conn, 1)[0]["action"] == "month_end.exported" or any(
        e["action"] == "month_end.exported" for e in audit.recent(conn, 3))
    assert audit.verify_chain(conn).ok


def test_month_bounds():
    assert month_end.month_bounds("2026-02") == ("2026-02-01", "2026-02-28")
    assert month_end.month_bounds("2024-02") == ("2024-02-01", "2024-02-29")
    assert month_end.month_bounds("2026-12") == ("2026-12-01", "2026-12-31")


def test_v5_database_upgrades_to_v6_keeping_every_proposal(settings):
    import re
    from pathlib import Path
    from private_ledger import db
    from private_ledger.workspaces import WorkspaceManager

    v5 = (Path(__file__).parent / "fixtures" / "client_schema_v5.sql").read_text(encoding="utf-8")
    ws = WorkspaceManager(settings).create("V5 Co")
    ws.db_path.unlink()
    for suffix in ("-wal", "-shm"):
        Path(str(ws.db_path) + suffix).unlink(missing_ok=True)
    conn = db.connect(ws.db_path)
    conn.executescript(v5)
    conn.execute("PRAGMA user_version = 5")
    with db.transaction(conn):
        conn.execute("INSERT INTO meta VALUES ('client_id', ?)", (ws.id,))
        conn.execute("INSERT INTO accounts (code, name, type) VALUES ('1000','Cash','asset'), ('6100','Fees','expense')")
        audit.record(conn, "RG", "workspace.created", f"client:{ws.id}")
    post(conn, "2026-03-20", "fee", [("6100", "25.00", None), ("1000", None, "25.00")])
    norm = lambda c: {r[0]: re.sub(r"\s+", " ", r[1]) for r in  # noqa: E731
                      c.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'")}
    before, rows = norm(conn), [tuple(r) for r in conn.execute("SELECT * FROM proposals ORDER BY id")]
    conn.close()
    conn = ws.connect()
    assert db.schema_version(conn) == db.SCHEMA_VERSION == 6
    assert [tuple(r) for r in conn.execute("SELECT * FROM proposals ORDER BY id")] == rows and norm(conn) == before
    assert len(list(ws.root.glob("client.sqlite3.v5-backup-*"))) == 1 and audit.verify_chain(conn).ok
    pid = review_queue.enqueue(conn, source="user:JD", kind="review_note",
                               payload={"title": "Check fee", "severity": "low", "finding": "Fee looks high this month"})
    assert review_queue.approve(conn, pid, "RG").note_acknowledged

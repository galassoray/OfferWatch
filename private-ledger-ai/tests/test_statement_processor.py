"""Statement processor (end-to-end): matches and drafts as proposals only, refuses outside its boundary."""

import json

import pytest

from conftest import FakeChat, FakeEmbedder, make_pdf
from private_ledger import practice
from private_ledger.controls import audit, ledger, reconciliation, review_queue
from private_ledger.services import Services

INTEREST = {"decision": "propose", "entries": [{
    "date": "2026-03-31", "memo": "March interest earned",
    "lines": [{"account": "1000", "debit": "1.25"}, {"account": "4000", "credit": "1.25"}],
    "rationale": "The statement shows interest earned of 1.25 on March 31.", "citations": ["S1"]}]}
TABLES = ("journal_entries", "journal_lines", "bank_matches", "bank_match_groups", "bank_match_voids")


class ScriptedLLM:
    def __init__(self, *replies):
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        self.calls = []

    def __call__(self, messages, schema):
        self.calls.append((messages, schema))
        return self.replies[min(len(self.calls), len(self.replies)) - 1]


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}


@pytest.fixture
def ready(settings):
    llm = ScriptedLLM(INTEREST)
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)
    res = practice.create_practice_workspace(svc, "RG")
    ws = svc.workspace(res.client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    return svc, ws, conn, llm, doc


def test_end_to_end_run_only_queues_proposals(ready, monkeypatch):
    svc, ws, conn, llm, doc = ready

    def forbidden(*a, **k):
        raise AssertionError("the processor reached a decision, posting or matching writer")

    for target, name in ((review_queue, "approve"), (review_queue, "reject"), (review_queue, "approve_batch"),
                         (ledger, "_post_approved_entry"), (reconciliation, "_record_approved_match"),
                         (reconciliation, "_record_approved_group"), (reconciliation, "_record_approved_unmatch")):
        monkeypatch.setattr(target, name, forbidden)
    before = counts(conn)
    r = svc.process_statement(ws.id, doc, "1000")
    assert r.status == "completed", r.message
    assert counts(conn) == before                                       # nothing recorded or posted
    assert len(r.match_proposal_ids) == 5 and len(r.entry_proposal_ids) == 1
    assert [s.name for s in r.steps] == ["Check the document", "Extract and match", "Diagnose exceptions",
                                         "Draft missing entries", "Raise review notes", "Next steps"]
    assert {s.name: s.status for s in r.steps}["Raise review notes"] == "skipped"   # only a missing line here
    assert all(s.status == "done" for s in r.steps if s.name != "Raise review notes")
    entry = review_queue.get_proposal(conn, r.entry_proposal_ids[0])
    assert entry["kind"] == "journal_entry" and entry["status"] == "pending"
    kinds = {review_queue.get_proposal(conn, p)["kind"] for p in r.match_proposal_ids}
    assert kinds == {"bank_match", "bank_match_group"}
    assert "run this again so the new entries are matched" in r.steps[-1].detail
    run = audit.recent(conn, 1)[0]
    d = json.loads(run["details"])
    assert run["target"] == "agent:statement-processor" and d["proposal_ids"] == r.proposal_ids
    assert [s["name"] for s in d["steps"]][-1] == "Next steps"


def test_after_approval_a_second_run_matches_the_new_entries(ready):
    svc, ws, conn, llm, doc = ready
    first = svc.process_statement(ws.id, doc, "1000")
    review_queue.approve_batch(conn, first.proposal_ids, "RG")
    second = svc.process_statement(ws.id, doc, "1000")
    assert second.entry_proposal_ids == [] and len(second.match_proposal_ids) == 1
    review_queue.approve_batch(conn, second.match_proposal_ids, "RG")
    third = svc.process_statement(ws.id, doc, "1000")
    assert third.proposal_ids == [] and third.steps[-1].detail.startswith("Nothing is waiting")
    assert audit.verify_chain(conn).ok


def test_no_entries_are_drafted_from_an_extraction_not_proven_complete(settings, tmp_path):
    extraction = {"lines": [{"date": "2026-03-31", "description": "Interest earned", "amount": "1.25", "source": "S1"}]}
    llm = ScriptedLLM(extraction)
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)
    ws = svc.workspaces.create("PDF Co")
    pdf = make_pdf(tmp_path / "march.pdf", ["First Bank statement period March 1 to March 31 2026\n"
                                            "March 31 2026 Interest earned 1.25"])
    doc = svc.ingest(ws.id, [(pdf, pdf.name)])[0].document_id
    r = svc.process_statement(ws.id, doc, "1000")
    assert r.status == "completed" and r.entry_proposal_ids == []
    step = next(s for s in r.steps if s.name == "Draft missing entries")
    assert step.status == "refused" and "not proven complete" in step.detail
    assert len(llm.calls) == 1                                    # extraction only; the drafter never ran
    # Instead of silence: one "needs your judgment" note saying why nothing was drafted.
    (note,) = review_queue.list_proposals(ws.connect())
    payload = json.loads(note["payload"])
    assert note["kind"] == "review_note" and payload["rule"] == "reconciliation:not_drafted_incomplete"
    assert "could not be proven read in full" in payload["finding"] and r.note_proposal_ids == [note["id"]]


def test_refuses_documents_that_are_not_statements_or_not_this_clients(settings, tmp_path):
    llm = ScriptedLLM(INTEREST)
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)
    ws = svc.workspaces.create("Invoice Co")
    inv = tmp_path / "invoice.txt"
    inv.write_text("INVOICE 2041\nBill to Smith Co\nTotal due 1,080.00\n", encoding="utf-8")
    doc = svc.ingest(ws.id, [(inv, inv.name)])[0].document_id
    r = svc.process_statement(ws.id, doc, "1000")
    assert r.status == "refused" and "does not look like a bank statement" in r.message
    other = svc.workspaces.create("Other Co")
    r2 = svc.process_statement(other.id, doc, "1000")
    assert r2.status == "refused" and "not an indexed document of this client" in r2.message
    assert llm.calls == [] and review_queue.list_proposals(ws.connect()) == []

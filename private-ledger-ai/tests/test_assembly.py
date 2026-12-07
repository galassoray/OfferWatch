"""Transaction assembler: one entry from several documents, every document cited, only enqueues."""

import json

import pytest

from conftest import FakeChat, FakeEmbedder
from private_ledger.agents import transaction_assembler as ta
from private_ledger.controls import audit, ledger, reconciliation, review_queue
from private_ledger.services import Services

INVOICE = ("INVOICE 2041\nAcme Plumbing LLC bills Smith Co\nInvoice date: April 3, 2026\n"
           "Pipe repair services 1,000.00\nSales tax 8% 80.00\nTotal due 1,080.00\n")
RECEIPT = "PAYMENT RECEIPT\nSmith Co paid invoice 2041 in full on April 20, 2026\nAmount received 1,080.00\n"
SHORT = "PAYMENT RECEIPT\nSmith Co paid on account on April 20, 2026\nAmount received 950.00\n"
PARTIAL = "PAYMENT RECEIPT\nSmith Co paid on account on April 20, 2026\nAmount received 1,000.00\n"
ENTRY = {"date": "2026-04-20", "memo": "Invoice 2041 paid by Smith Co",
         "lines": [{"account": "1000", "debit": "1080.00"}, {"account": "4000", "credit": "1000.00"},
                   {"account": "2200", "credit": "80.00"}],
         "rationale": "Invoice 2041 shows services 1,000.00 and tax 80.00; the receipt shows 1,080.00 received.",
         "citations": ["S1", "S2"]}
WRITERS = ((review_queue, "approve"), (review_queue, "reject"), (review_queue, "approve_batch"),
           (ledger, "_post_approved_entry"), (reconciliation, "_record_approved_match"),
           (reconciliation, "_record_approved_group"), (reconciliation, "_record_approved_unmatch"))
TABLES = ("journal_entries", "journal_lines", "bank_matches", "bank_match_groups", "bank_match_voids")


class Script:
    def __init__(self, *replies):
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        self.calls = []

    def __call__(self, messages, schema):
        self.calls.append(messages)
        return self.replies[min(len(self.calls), len(self.replies)) - 1]


def propose(*entries):
    return {"decision": "propose", "entries": list(entries)}


@pytest.fixture
def setup(settings, tmp_path):
    def make(*replies, docs=(("invoice_2041.txt", INVOICE), ("receipt_2041.txt", RECEIPT))):
        llm = Script(*replies)
        svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)
        ws = svc.workspaces.create(f"Acme {len(svc.workspaces.list())}")
        ids = []
        for name, text in docs:
            path = tmp_path / name
            path.write_text(text, encoding="utf-8")
            ids.append(svc.ingest(ws.id, [(path, name)])[0].document_id)
        return svc, ws, ws.connect(), llm, ids
    return make


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}


def forbid(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("the assembler reached a decision, posting or matching writer")
    for target, name in WRITERS:
        monkeypatch.setattr(target, name, forbidden)


def test_assembles_one_entry_citing_every_document_and_only_enqueues(setup, monkeypatch):
    svc, ws, conn, llm, ids = setup(propose(ENTRY))
    forbid(monkeypatch)
    before = counts(conn)
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "proposed", r.message
    assert counts(conn) == before and len(llm.calls) == 1
    (p,) = review_queue.list_proposals(conn)
    assert p["id"] == r.proposal_id and p["kind"] == "journal_entry" and p["status"] == "pending"
    assert p["source"] == "agent:transaction-assembler"
    cites = json.loads(p["citations"])
    assert {c["document"] for c in cites if c.get("type") == "document"} == {"invoice_2041.txt", "receipt_2041.txt"}
    assembly = next(c for c in cites if c["type"] == "assembly")
    assert assembly["document_ids"] == ids and assembly["shared_amounts"][0] == "1,080.00"
    assert next(c for c in cites if c["type"] == "evidence")["strength"] == "strong"
    prompt = llm.calls[0][1]["content"]
    assert "describe ONE transaction" in prompt and "1,080.00" in prompt
    run = json.loads(audit.recent(conn, 1)[0]["details"])
    assert run["outcome"] == "proposed" and run["document_ids"] == ids and run["proposal_ids"] == [r.proposal_id]
    # The same set again: the duplicate guard sees the pending entry, so nothing new is queued.
    again = svc.assemble_entry(ws.id, ids, raise_note=False)
    assert again.status == "declined" and "already in the books" in again.message
    assert audit.verify_chain(conn).ok


def test_an_entry_that_leaves_a_document_out_is_repaired_or_declined(setup):
    only_invoice = {**ENTRY, "citations": ["S1"]}
    svc, ws, conn, llm, ids = setup(propose(only_invoice), propose(ENTRY))
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "proposed" and len(llm.calls) == 2
    assert "does not cite receipt_2041.txt" in llm.calls[1][-1]["content"]

    svc, ws, conn, llm, ids = setup(propose(only_invoice))
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "declined" and "does not cite receipt_2041.txt" in r.message
    assert [p["kind"] for p in review_queue.list_proposals(conn)] == ["review_note"]


def test_two_transactions_are_not_one_entry(setup):
    second = {**ENTRY, "date": "2026-04-03", "lines": [{"account": "1100", "debit": "1080.00"},
                                                        {"account": "4000", "credit": "1000.00"},
                                                        {"account": "2200", "credit": "80.00"}]}
    svc, ws, conn, llm, ids = setup(propose(ENTRY, second))
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "declined" and "exactly one entry is required (2 were drafted)" in r.message
    assert len(llm.calls) == 2 and r.proposal_id is None


def test_documents_without_a_shared_amount_get_a_judgment_note_and_no_model_call(setup, monkeypatch):
    svc, ws, conn, llm, ids = setup(propose(ENTRY), docs=(("invoice_2041.txt", INVOICE), ("receipt.txt", SHORT)))
    forbid(monkeypatch)
    before = counts(conn)
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "declined" and llm.calls == [] and counts(conn) == before
    assert "no amount appears in all 2 documents" in r.message and "receipt.txt shows 950.00" in r.message
    (note,) = review_queue.list_proposals(conn)
    payload = json.loads(note["payload"])
    assert note["kind"] == "review_note" and note["id"] == r.note_proposal_id
    assert payload["rule"] == "assembly:needs_judgment" and payload["document_ids"] == ids
    assert payload["title"].startswith("Needs your judgment") and "partial payment" in payload["suggested_action"]
    # Not raised twice for the same documents.
    assert svc.assemble_entry(ws.id, ids).note_proposal_id is None
    assert len(review_queue.list_proposals(conn)) == 1


def test_unsupported_amounts_and_model_doubts_are_declined_with_reasons(setup):
    invented = {**ENTRY, "lines": [{"account": "1000", "debit": "1090.00"}, {"account": "4000", "credit": "1090.00"}]}
    svc, ws, conn, llm, ids = setup(propose(invented))
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "declined" and "weak evidence" in r.message
    svc, ws, conn, llm, ids = setup({"decision": "no_entry", "reason": "the receipt names a different customer"})
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "declined" and "different customer" in r.message and r.note_proposal_id
    note = json.loads(review_queue.get_proposal(conn, r.note_proposal_id)["payload"])
    assert "different customer" in note["finding"]


def test_refuses_other_clients_documents_and_wrong_counts_before_any_model_call(setup):
    svc, ws, conn, llm, ids = setup(propose(ENTRY))
    other = svc.workspaces.create("Other Co")
    r = svc.assemble_entry(other.id, ids)
    assert r.status == "refused" and "not an indexed document of this client" in r.message
    assert svc.assemble_entry(ws.id, ids[:1]).status == "refused"
    assert llm.calls == [] and review_queue.list_proposals(conn) == [] and \
        review_queue.list_proposals(other.connect()) == []


def test_candidate_groups_pair_documents_with_the_same_total(setup):
    svc, ws, conn, llm, ids = setup(docs=(("invoice_2041.txt", INVOICE), ("receipt_2041.txt", RECEIPT),
                                         ("receipt.txt", SHORT)))
    assert ta.candidate_groups(ws, ids) == [(ids[:2], 108000)]
    assert ta.amounts_in("Total 1,080.00 and 80.00, ref 12.5, -25.10") == {108000, 8000, 2510}


def test_a_partial_payment_is_not_assembled_as_a_full_one(setup):
    svc, ws, conn, llm, ids = setup(propose(ENTRY), docs=(("invoice_2041.txt", INVOICE), ("receipt.txt", PARTIAL)))
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "declined" and len(llm.calls) == 2
    # No reference ties the payment to invoice 2041, so it is not treated as a partial payment either.
    assert "an entry totals 1,080.00, which is not the transaction's amount (1,000.00); receipt.txt does not " \
           "show it" in r.message
    note = json.loads(review_queue.get_proposal(conn, r.note_proposal_id)["payload"])
    assert "partial payment" in note["suggested_action"]

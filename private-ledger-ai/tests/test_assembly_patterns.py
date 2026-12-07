"""Deeper assembly: partial payments, several receipts summing to one charge, books context,
grouping explanations. Every path only enqueues."""

import json

from test_assembly import INVOICE, RECEIPT, Script, counts, forbid, propose, setup  # noqa: F401  (fixture)
from private_ledger.agents import transaction_assembler as ta
from private_ledger.controls import review_queue

PAYMENT = "PAYMENT RECEIPT\nSmith Co paid invoice 2041 on April 20, 2026\nAmount received 1,000.00\n"
BALANCE = "STATEMENT OF ACCOUNT\nSmith Co\nRemaining balance 80.00 as of April 30, 2026\n"
ON_ACCOUNT = "PAYMENT RECEIPT\nSmith Co paid on account on April 20, 2026\nAmount received 1,000.00\n"
INVOICE_ENTRY = {"date": "2026-04-03", "memo": "Invoice 2041 to Smith Co",
                 "lines": [{"account": "1100", "debit": "1080.00"}, {"account": "4000", "credit": "1000.00"},
                           {"account": "2200", "credit": "80.00"}],
                 "rationale": "Invoice 2041: services 1,000.00 plus tax 80.00.", "citations": ["S1"]}
PAYMENT_ENTRY = {"date": "2026-04-20", "memo": "Partial payment of invoice 2041",
                 "lines": [{"account": "1000", "debit": "1000.00"}, {"account": "1100", "credit": "1000.00"}],
                 "rationale": "Smith Co paid 1,000.00 of invoice 2041.", "citations": ["S2"]}
PAPER = "RECEIPT Office Depot\nApril 12, 2026\nPrinter paper 180.00\n"
TONER = "RECEIPT Office Depot\nApril 13, 2026\nToner 120.00\n"
CARD = "CARD STATEMENT April 2026\nApril 14, 2026 Office Depot 300.00\nApril 18, 2026 Fuel 64.10\n"
SUPPLIES = {"date": "2026-04-14", "memo": "Office Depot supplies (two receipts, one card charge)",
            "lines": [{"account": "6000", "debit": "300.00"}, {"account": "2100", "credit": "300.00"}],
            "rationale": "Receipts of 180.00 and 120.00 add up to the 300.00 card charge.",
            "citations": ["S1", "S2", "S3"]}


def test_a_partial_payment_becomes_the_invoice_and_the_payment(setup, monkeypatch):
    svc, ws, conn, llm, ids = setup(propose(INVOICE_ENTRY, PAYMENT_ENTRY),
                                    docs=(("invoice_2041.txt", INVOICE), ("payment_2041.txt", PAYMENT)))
    forbid(monkeypatch)
    before = counts(conn)
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "proposed", r.message
    assert counts(conn) == before and len(r.entry_proposal_ids) == 2 and r.pattern == "partial"
    assert "partial payment: invoice_2041.txt totals 1,080.00, payment_2041.txt pays 1,000.00, leaving 80.00 " \
           "open (both refer to 2041)" in r.grouped_because
    rows = [review_queue.get_proposal(conn, p) for p in r.entry_proposal_ids]
    assert all(p["status"] == "pending" and p["kind"] == "journal_entry" for p in rows)
    assembly = next(c for c in json.loads(rows[1]["citations"]) if c["type"] == "assembly")
    assert assembly["pattern"] == "partial" and assembly["references"] == ["2041"]
    prompt = llm.calls[0][1]["content"]
    assert "at most TWO entries" in prompt and "Do not record the balance 80.00" in prompt


def test_an_invoice_already_in_the_books_is_not_recorded_again(setup):
    svc, ws, conn, llm, ids = setup(propose(INVOICE_ENTRY, PAYMENT_ENTRY), propose(PAYMENT_ENTRY),
                                    docs=(("invoice_2041.txt", INVOICE), ("payment_2041.txt", PAYMENT)))
    posted = review_queue.approve(conn, review_queue.enqueue(conn, source="user:RG", kind="journal_entry",
                                                             payload={k: INVOICE_ENTRY[k] for k in
                                                                      ("date", "memo", "lines")}), "RG")
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "proposed" and len(r.entry_proposal_ids) == 1 and len(llm.calls) == 2
    prompt = llm.calls[0][1]["content"]
    assert f"journal entry #{posted.journal_entry_id}" in prompt and "is ALREADY in the books" in prompt
    assert "exactly one entry is required (2 were drafted)" in llm.calls[1][-1]["content"]
    p = json.loads(review_queue.get_proposal(conn, r.entry_proposal_ids[0])["payload"])
    assert p["memo"] == "Partial payment of invoice 2041"
    assert any("(same reference)" in c for c in r.context)


def test_a_balance_note_ties_a_payment_without_a_reference(setup):
    svc, ws, conn, llm, ids = setup(propose(INVOICE_ENTRY, {**PAYMENT_ENTRY, "citations": ["S2", "S3"]}),
                                    docs=(("invoice_2041.txt", INVOICE), ("payment.txt", ON_ACCOUNT),
                                          ("balance.txt", BALANCE)))
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "proposed", r.message
    assert r.pattern == "partial" and "balance.txt shows the remaining balance" in r.grouped_because


def test_several_receipts_summing_to_one_card_charge_are_one_entry(setup, monkeypatch):
    svc, ws, conn, llm, ids = setup(propose(SUPPLIES), docs=(("paper.txt", PAPER), ("toner.txt", TONER),
                                                             ("card.txt", CARD)))
    forbid(monkeypatch)
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "proposed", r.message
    assert r.pattern == "sum" and len(r.entry_proposal_ids) == 1
    assert r.grouped_because == ("the amounts add up: 180.00 (paper.txt) + 120.00 (toner.txt) = 300.00 (card.txt)")
    # An entry for a different amount is refused.
    svc, ws, conn, llm, ids = setup(propose({**SUPPLIES, "lines": [{"account": "6000", "debit": "180.00"},
                                                                  {"account": "2100", "credit": "180.00"}]}),
                                    docs=(("paper.txt", PAPER), ("toner.txt", TONER), ("card.txt", CARD)))
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "declined" and "not the transaction's amount (300.00)" in r.message


def test_ambiguous_sums_and_recorded_transactions_are_declined_before_the_model(setup):
    two_ways = "CARD STATEMENT\nApril 14 Office Depot 300.00\nApril 15 Staples 300.00\nApril 16 Cafe 220.00\n"
    svc, ws, conn, llm, ids = setup(propose(SUPPLIES), docs=(("paper.txt", PAPER + "Bag 100.00\n"),
                                                             ("toner.txt", TONER), ("card.txt", two_ways)))
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "declined" and "more than one combination" in r.message and llm.calls == []
    # The same transaction (same amount and the invoice number in the memo) is already posted.
    svc, ws, conn, llm, ids = setup(propose(INVOICE_ENTRY))
    review_queue.approve(conn, review_queue.enqueue(conn, source="user:RG", kind="journal_entry", payload={
        "date": "2026-04-20", "memo": "Invoice 2041 paid", "lines": [{"account": "1000", "debit": "1080.00"},
                                                                     {"account": "1100", "credit": "1080.00"}]}), "RG")
    r = svc.assemble_entry(ws.id, ids)
    assert r.status == "declined" and "already in the books" in r.message and llm.calls == []
    assert r.note_proposal_id is None                       # no decision needed: it is recorded


def test_judgment_notes_carry_the_figures_and_likely_readings(setup):
    short = "PAYMENT RECEIPT\nSmith Co paid on April 20, 2026\nAmount received 950.00\n"
    svc, ws, conn, llm, ids = setup(propose(INVOICE_ENTRY), docs=(("invoice_2041.txt", INVOICE),
                                                                  ("receipt.txt", short)))
    r = svc.assemble_entry(ws.id, ids)
    note = json.loads(review_queue.get_proposal(conn, r.note_proposal_id)["payload"])
    assert "Figures: invoice_2041.txt: 1,080.00, 1,000.00, 80.00; receipt.txt: 950.00" in note["finding"]
    assert "a partial payment or a discount: receipt.txt (950.00) is 130.00 less than invoice_2041.txt " \
           "(1,080.00)" in note["finding"] and "a fee taken out" in note["finding"]


def test_candidate_groups_find_same_total_partial_and_sum_groups(setup):
    svc, ws, conn, llm, ids = setup(docs=(("invoice_2041.txt", INVOICE), ("payment_2041.txt", PAYMENT),
                                         ("paper.txt", PAPER), ("toner.txt", TONER),
                                         ("deposit.txt", "CARD CHARGE SLIP\nOffice Depot 300.00\n"),
                                         ("lonely.txt", "RECEIPT Cafe 7.25\n")))
    inv, pay, paper, toner, slip, lonely = ids
    groups = ta.candidate_groups(ws, ids)
    assert ([inv, pay], 100000) in groups and ([paper, toner, slip], 30000) in groups
    assert all(lonely not in g for g, _ in groups)
    assert ta.references_in("Invoice No. INV-2041 / PO# 77812") == {"INV-2041", "77812"}

""""Needs your judgment" notes: declines become clear review notes, only when a person must decide."""

import json
from types import SimpleNamespace as NS

from conftest import FakeChat, FakeEmbedder
from test_automation import RouterLLM, counts, forbid_writers
from private_ledger import practice
from private_ledger.agents import judgment
from private_ledger.controls import review_queue
from private_ledger.services import Services


def declined(message, *codes, rejected=0):
    return NS(status="declined", message=f"No proposal made: {message}", errors=[{"code": c} for c in codes],
              rejected_drafts=rejected)


def test_explain_says_what_is_missing_and_what_to_check_or_stays_silent():
    assert judgment.explain(declined("already in the books as journal entry #4", "duplicate", rejected=1)) is None
    assert judgment.explain(NS(status="error", message="Agent failed: connection refused", errors=[])) is None
    assert judgment.explain(NS(status="proposed", message="", errors=[])) is None
    # A garbage draft that also resembles an existing entry still needs a person: the document is not handled.
    both = declined("weak evidence: 25.00 not in the text; already in the books as journal entry #6",
                    "weak_evidence", "duplicate", rejected=1)
    assert "not in the document" in judgment.explain(both)[0]
    what, check = judgment.explain(declined("weak evidence: amount(s) 999.00 do not appear", "weak_evidence", rejected=1))
    assert "not in the document" in what and "999.00" in what and "voucher form" in check
    what, check = judgment.explain(declined("period_locked at entry: closed through 2026-03-31", "period_locked", rejected=1))
    assert "locked period" in what and "never changes the lock" in check
    what, check = judgment.explain(declined("account_unknown at line 2: 9999", "account_unknown", rejected=1))
    assert "not in the chart" in what and "Chart of Accounts" in check
    what, check = judgment.explain(declined("the receipt is illegible"))
    assert what == "the AI found no entry it could support: the receipt is illegible" and "dismiss" in check


def test_a_receipt_with_no_entry_gets_a_note_and_a_memo_does_not(settings, tmp_path, monkeypatch):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspaces.create("Coffee Co")
    ids = {}
    for name, text in (("coffee.txt", "RECEIPT Corner Cafe\nApril 2, 2026\nThank you for your visit\n"),
                       ("memo.txt", "MEMO to file\nThe client called about the April schedule.\n")):
        (tmp_path / name).write_text(text, encoding="utf-8")
        ids[name] = svc.ingest(ws.id, [(tmp_path / name, name)])[0].document_id
    conn = ws.connect()
    forbid_writers(monkeypatch)
    before = counts(conn)
    r = svc.process_documents(ws.id)
    assert counts(conn) == before
    by = {o.name: o for o in r.outcomes}
    assert by["coffee.txt"].status == "summarized" and by["coffee.txt"].doc_type == "receipt"
    assert by["memo.txt"].note_proposal_id is None
    note = review_queue.get_proposal(conn, by["coffee.txt"].note_proposal_id)
    payload = json.loads(note["payload"])
    assert note["status"] == "pending" and payload["title"] == "Needs your judgment: coffee.txt"
    assert payload["finding"].startswith("No entry was proposed for coffee.txt (receipt): the AI found no entry")
    assert payload["document_ids"] == [ids["coffee.txt"]] and payload["severity"] == "medium"
    assert "Figures: coffee.txt shows no amount, dated 2026-04-02" in payload["finding"]
    assert "Most likely: it records a transaction the AI could not classify" in payload["finding"]


def test_a_missing_statement_line_the_drafter_cannot_support_becomes_a_note(settings, monkeypatch):
    no_entry = '{"decision": "no_entry", "reason": "the statement line does not say what the interest is for"}'
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: no_entry)
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    forbid_writers(monkeypatch)
    before = counts(conn)
    r = svc.process_statement(ws.id, doc, "1000")
    assert counts(conn) == before and r.entry_proposal_ids == []
    (pid,) = r.note_proposal_ids
    payload = json.loads(review_queue.get_proposal(conn, pid)["payload"])
    assert payload["rule"] == "reconciliation:needs_judgment" and "Interest earned" in payload["title"]
    assert "does not say what the interest is for" in payload["finding"]
    step = next(s for s in r.steps if s.name == "Draft missing entries")
    assert '1 "needs your judgment" review note(s) explain why' in step.detail
    # Processing the statement again does not raise the same note twice.
    assert svc.process_statement(ws.id, doc, "1000").note_proposal_ids == []


def test_judgment_notes_are_high_priority(settings):
    from private_ledger.ui import queries as q
    no_entry = '{"decision": "no_entry", "reason": "unclear"}'
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: no_entry)
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    r = svc.process_statement(ws.id, conn.execute("SELECT id FROM documents").fetchone()["id"], "1000")
    item = next(p for p in q.priority_items(ws) if p.proposal_id == r.note_proposal_ids[0])
    assert item.high and item.blocks_reconciliation and "needs your judgment" in item.reason
    assert r.note_proposal_ids[0] in [row[0] for row in q.queue_rows(ws, "High priority")]
    assert any(line.startswith("1 item(s) need your judgment") for line in q.attention(ws).lines)

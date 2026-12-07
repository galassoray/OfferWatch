"""Alternative entry sketches beside judgment notes: from the client's history, evidence-checked,
only enqueued; richer notes with figures and likely readings."""

import json

from conftest import FakeChat, FakeEmbedder
from test_automation import counts, forbid_writers
from private_ledger import practice
from private_ledger.agents import alternatives
from private_ledger.controls import review_queue
from private_ledger.controls.priority import review_priority
from private_ledger.entries.common import read_chart
from private_ledger.services import Services

NO_ENTRY = '{"decision": "no_entry", "reason": "not sure which account"}'


def post(conn, date, memo, dr, cr, amount):
    return review_queue.approve(conn, review_queue.enqueue(conn, source="user:RG", kind="journal_entry", payload={
        "date": date, "memo": memo, "lines": [{"account": dr, "debit": amount}, {"account": cr, "credit": amount}]}),
        "RG").journal_entry_id


def test_a_statement_line_gets_an_alternative_from_history_beside_its_note(settings, monkeypatch):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: NO_ENTRY)
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    past = post(conn, "2026-02-28", "Interest earned February", "1000", "4000", "0.90")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    forbid_writers(monkeypatch)
    before = counts(conn)
    r = svc.process_statement(ws.id, doc, "1000")
    assert counts(conn) == before
    (alt,) = r.alternative_proposal_ids
    p = review_queue.get_proposal(conn, alt)
    payload, cites = json.loads(p["payload"]), json.loads(p["citations"])
    assert p["status"] == "pending" and p["source"] == "agent:alternative-sketcher"
    assert payload["date"] == "2026-03-31" and payload["lines"] == [{"account": "1000", "debit": "1.25"},
                                                                   {"account": "4000", "credit": "1.25"}]
    assert {"type": "alternative", "follows_entry": past} in cites
    assert next(c for c in cites if c["type"] == "evidence")["strength"] == "strong"
    assert f"past entry #{past}" in p["rationale"] and "Approve at most one" in p["rationale"]
    (note_id,) = r.note_proposal_ids
    note = json.loads(review_queue.get_proposal(conn, note_id)["payload"])
    assert f"#{alt} Dr 1000 Operating cash / Cr 4000" in note["finding"]
    assert "Figures: statement line 2026-03-31 'Interest earned' 1.25 on account 1000" in note["finding"]
    assert "Most likely: it looks like interest earned" in note["finding"]
    item = next(i for i in review_priority(conn, read_chart(ws), None) if i.proposal_id == alt)
    assert item.group == 4 and item.blocks_reconciliation and "approve at most one" in item.reason
    assert set(r.proposal_ids) >= {alt, note_id}


def test_two_alternatives_for_a_document_warn_each_other(settings, tmp_path, monkeypatch):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: NO_ENTRY)
    ws = svc.workspaces.create("Cafe Co")
    conn = ws.connect()
    post(conn, "2026-02-10", "Corner Cafe client lunch", "6000", "1000", "40.00")
    post(conn, "2026-02-20", "Corner Cafe catering on account", "6100", "2000", "300.00")
    (tmp_path / "cafe.txt").write_text("RECEIPT Corner Cafe\nMarch 2, 2026\nLunch total 12.50\n", encoding="utf-8")
    svc.ingest(ws.id, [(tmp_path / "cafe.txt", "cafe.txt")])
    forbid_writers(monkeypatch)
    r = svc.process_documents(ws.id)
    (o,) = r.outcomes
    assert len(o.alternative_ids) == 2 and o.note_proposal_id
    first, second = (review_queue.get_proposal(conn, i) for i in o.alternative_ids)
    assert json.loads(first["payload"])["date"] == "2026-03-02"
    ev2 = next(c for c in json.loads(second["citations"]) if c["type"] == "evidence")
    assert f"possible duplicate of proposal #{first['id']}" in " ".join(ev2["notes"])
    note = json.loads(review_queue.get_proposal(conn, o.note_proposal_id)["payload"])
    assert "Figures: cafe.txt shows 12.50, dated 2026-03-02" in note["finding"]
    assert "approve at most one, or none" in note["finding"]
    assert "2 alternative entries beside them" in r.message
    assert set(r.proposal_ids) == {*o.alternative_ids, o.note_proposal_id}


def test_no_history_or_an_existing_entry_means_no_sketch(settings, tmp_path):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: NO_ENTRY)
    ws = svc.workspaces.create("New Co")
    conn = ws.connect()
    (tmp_path / "cafe.txt").write_text("RECEIPT Corner Cafe\nMarch 2, 2026\nLunch total 12.50\n", encoding="utf-8")
    doc = svc.ingest(ws.id, [(tmp_path / "cafe.txt", "cafe.txt")])[0].document_id
    assert alternatives.sketch_for_document(ws, doc, "RG") == []
    post(conn, "2026-02-10", "Corner Cafe client lunch", "6000", "1000", "40.00")
    post(conn, "2026-03-02", "Corner Cafe lunch", "6000", "1000", "12.50")     # already booked
    assert alternatives.sketch_for_document(ws, doc, "RG") == []
    run = json.loads(conn.execute("SELECT details FROM audit_log WHERE action = 'agent.run' ORDER BY seq DESC "
                                  "LIMIT 1").fetchone()["details"])
    assert run["outcome"] == "declined" and "no similar posted entry" in run["message"]


def test_first_date_reads_common_forms():
    assert alternatives.first_date("Paid on April 9, 2026") == "2026-04-09"
    assert alternatives.first_date("9 Apr 2026") == "2026-04-09"
    assert alternatives.first_date("date 4/9/2026") == "2026-04-09"
    assert alternatives.first_date("2026-04-09 card") == "2026-04-09"
    assert alternatives.first_date("no date here") is None


def test_generic_words_do_not_tie_a_document_to_history(settings, tmp_path):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: NO_ENTRY)
    ws = svc.workspaces.create("Generic Co")
    conn = ws.connect()
    post(conn, "2026-02-03", "Invoice 102 paid by check", "1000", "4000", "500.00")
    post(conn, "2026-02-05", "March rent - Landlord LLC", "6300", "1000", "500.00")
    (tmp_path / "inv.txt").write_text("INVOICE 3001\nAcme bills Jones Co\nMarch 5, 2026\nTotal due 500.00\n",
                                      encoding="utf-8")
    doc = svc.ingest(ws.id, [(tmp_path / "inv.txt", "inv.txt")])[0].document_id
    assert alternatives.sketch_for_document(ws, doc, "RG") == []
    post(conn, "2026-02-07", "Jones Co consulting", "1100", "4000", "250.00")
    (sk,) = alternatives.sketch_for_document(ws, doc, "RG")
    assert "following journal entry" in sk.description and "Jones Co consulting" in sk.description


def test_bulk_approval_never_includes_alternatives(settings, tmp_path):
    from private_ledger.ui import queries as q
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: NO_ENTRY)
    ws = svc.workspaces.create("Bulk Co")
    conn = ws.connect()
    post(conn, "2026-02-10", "Corner Cafe client lunch", "6000", "1000", "40.00")
    (tmp_path / "cafe.txt").write_text("RECEIPT Corner Cafe\nMarch 2, 2026\nLunch total 12.50\n", encoding="utf-8")
    svc.ingest(ws.id, [(tmp_path / "cafe.txt", "cafe.txt")])
    r = svc.process_documents(ws.id)
    alts = set(r.outcomes[0].alternative_ids)
    assert alts and q.alternatives_among(ws, r.proposal_ids) == alts
    assert not alts & {i for _, _, ids in q.pending_runs(ws) for i in ids}

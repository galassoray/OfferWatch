"""One-click actions: each enqueues only (writers unreachable, books unchanged), is refused when not
safe, and is offered only when available."""

import json

import pytest

from conftest import FakeChat, FakeEmbedder
from test_automation import RouterLLM, forbid_writers, snapshot
from private_ledger import actions, practice
from private_ledger.controls import review_queue
from private_ledger.services import Services

NO_ENTRY = '{"decision": "no_entry", "reason": "unclear"}'


@pytest.fixture
def recon_books(settings):
    def make(complete=None):
        svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=complete or RouterLLM())
        ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
        conn = ws.connect()
        review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
        doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
        svc.reconcile(ws.id, doc, "1000")
        line = next(e for e in actions.latest_run_for(conn, doc, "1000")["exceptions"]
                    if e["category"] == "not_in_books")
        return svc, ws, conn, doc, line
    return make


def only_pending_added(conn, before, result):
    after = snapshot(conn)
    assert {k: v for k, v in after.items() if k not in ("proposals", "seq")} == \
        {k: v for k, v in before.items() if k not in ("proposals", "seq")}
    assert all(after["proposals"][p] == row for p, row in before["proposals"].items())
    new = set(after["proposals"]) - set(before["proposals"])
    assert new == set(result.proposal_ids)
    assert all(review_queue.get_proposal(conn, p)["status"] == "pending" for p in new)
    rows = conn.execute("SELECT action FROM audit_log WHERE seq > ?", (before["seq"],)).fetchall()
    assert not {r["action"] for r in rows} & {"ledger.posted", "proposal.approved", "proposal.rejected",
                                              "reconciliation.matched", "reconciliation.group_matched",
                                              "reconciliation.unmatched", "period_lock.changed"}
    return new


def test_draft_entry_for_a_statement_line_only_enqueues_and_is_not_repeated(recon_books, monkeypatch):
    svc, ws, conn, doc, line = recon_books()
    act = actions.target("draft_line", doc, "1000", line["line_ref"])
    assert actions.available(ws, act) == (True, "")
    forbid_writers(monkeypatch)
    before = snapshot(conn)
    r = actions.perform(svc, ws.id, act)
    assert r.ok and len(r.proposal_ids) == 1 and f"Proposal #{r.proposal_ids[0]} added to the Review Queue" in r.message
    only_pending_added(conn, before, r)
    ok, why = actions.available(ws, act)
    assert not ok and f"an entry for this line is already waiting: #{r.proposal_ids[0]}" in why
    again = actions.perform(svc, ws.id, act)
    assert not again.ok and "not done" in again.message and again.proposal_ids == []


def test_lines_pointing_at_existing_entries_are_never_drafted(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    # The interest is booked on the wrong side: the statement line now points at that entry.
    review_queue.approve(conn, review_queue.enqueue(conn, source="user:RG", kind="journal_entry", payload={
        "date": "2026-03-31", "memo": "Interest", "lines": [{"account": "4000", "debit": "1.25"},
                                                             {"account": "1000", "credit": "1.25"}]}), "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    svc.reconcile(ws.id, doc, "1000")
    line = next(e for e in actions.latest_run_for(conn, doc, "1000")["exceptions"] if "Interest" in e["description"])
    assert line["category"] == "booked_backwards"
    ok, why = actions.available(ws, actions.target("draft_line", doc, "1000", line["line_ref"]))
    assert not ok and "count it twice" in why
    assert not actions.available(ws, actions.target("draft_missing", doc, "1000"))[0]
    ok, why = actions.available(ws, actions.target("draft_line", doc, "1000", "no-such-line"))
    assert not ok and "not in the latest reconciliation" in why


def test_draft_missing_sketches_and_document_actions_only_enqueue(recon_books, monkeypatch):
    svc, ws, conn, doc, line = recon_books(lambda m, s: NO_ENTRY)
    # History that the sketcher can follow.
    review_queue.approve(conn, review_queue.enqueue(conn, source="user:RG", kind="journal_entry", payload={
        "date": "2026-02-28", "memo": "Interest earned February", "lines": [
            {"account": "1000", "debit": "0.90"}, {"account": "4000", "credit": "0.90"}]}), "RG")
    forbid_writers(monkeypatch)
    for act in (actions.target("draft_missing", doc, "1000"), actions.target("sketch_line", doc, "1000",
                                                                            line["line_ref"]),
                actions.target("draft_doc", doc), actions.target("anomaly", "2026-03")):
        before = snapshot(conn)
        r = actions.perform(svc, ws.id, act)
        only_pending_added(conn, before, r)
    sketch = [p for p in review_queue.list_proposals(conn) if p["source"] == "agent:alternative-sketcher"]
    assert len(sketch) == 1


def test_prepare_reversal_from_a_finding_only_enqueues_once(recon_books, monkeypatch):
    svc, ws, conn, doc, line = recon_books()
    note = review_queue.enqueue(conn, source="agent:anomaly-reviewer", kind="review_note", payload={
        "title": "Entries #2 and #3 look alike", "severity": "medium", "finding": "Same amount and accounts twice",
        "rule": "duplicate_entries", "entry_ids": [2, 3]})
    offered = actions.for_proposal(ws, review_queue.get_proposal(conn, note))
    assert offered == [("Prepare Reversal of Journal Entry #3", f"act:reverse:3:{note}")]
    forbid_writers(monkeypatch)
    before = snapshot(conn)
    r = actions.perform(svc, ws.id, offered[0][1], proposer="RG")
    (pid,) = only_pending_added(conn, before, r)
    p = review_queue.get_proposal(conn, pid)
    assert p["source"] == "user:RG" and f"Review note #{note}" in p["rationale"]
    assert any(c.get("type") == "reversal_of" and c["journal_entry_id"] == 3 for c in json.loads(p["citations"]))
    assert actions.for_proposal(ws, review_queue.get_proposal(conn, note)) == []      # hidden once waiting
    assert not actions.perform(svc, ws.id, offered[0][1], proposer="RG").ok


def test_reversal_is_dated_after_the_lock(recon_books):
    from private_ledger.controls import period
    svc, ws, conn, doc, line = recon_books()
    period.set_period_lock(conn, "2026-03-31", "RG", "March closed")
    r = actions.perform(svc, ws.id, actions.target("reverse", 3), proposer="RG")
    assert r.ok and json.loads(review_queue.get_proposal(conn, r.proposal_ids[0])["payload"])["date"] == "2026-04-01"
    assert period.get_period_lock(conn) == "2026-03-31"


def test_judgment_notes_offer_their_actions(recon_books):
    svc, ws, conn, doc, line = recon_books(lambda m, s: NO_ENTRY)
    pr = svc.process_statement(ws.id, doc, "1000")
    note = review_queue.get_proposal(conn, pr.note_proposal_ids[0])
    labels = [label for label, _ in actions.for_proposal(ws, note)]
    assert labels == ["Draft Entry for This Line with the AI", "Draft Alternative from History"]
    assert actions.for_proposal(ws, review_queue.get_proposal(conn, 1)) == []           # approved entry: none


def test_unknown_or_foreign_actions_do_nothing(recon_books, settings):
    svc, ws, conn, doc, line = recon_books()
    other = svc.workspaces.create("Other Co")
    for act in ("act:drop_tables", "act:reverse:999", f"act:draft_doc:{doc}"):
        ok, _ = actions.available(other, act)
        assert not ok, act
        assert not actions.perform(svc, other.id, act).ok

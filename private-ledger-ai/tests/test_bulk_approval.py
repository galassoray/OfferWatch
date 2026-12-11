"""Bulk approval: one named reviewer, every proposal re-validated individually, every outcome recorded."""

import json
import sqlite3

import pytest

from private_ledger.controls import audit, period, review_queue

FEE = {"date": "2026-04-28", "memo": "Bank fee", "lines": [{"account": "6100", "debit": "25.00"},
                                                           {"account": "1000", "credit": "25.00"}]}


@pytest.fixture
def ws(services):
    return services.workspaces.create("Acme Plumbing")


def queue(conn, payload, source="user:JD"):
    return review_queue.enqueue(conn, source=source, kind="journal_entry", payload=payload)


def posted(conn):
    return conn.execute("SELECT COUNT(*) FROM journal_entries WHERE status = 'posted'").fetchone()[0]


def events(conn, action):
    return [json.loads(r["details"]) | {"_actor": r["actor"]} for r in
            conn.execute("SELECT actor, details FROM audit_log WHERE action = ? ORDER BY seq", (action,))]


def test_valid_items_post_invalid_stay_pending_decided_are_skipped(ws):
    conn = ws.connect()
    good1 = queue(conn, FEE)
    bad = queue(conn, {**FEE, "lines": [FEE["lines"][0], {"account": "1000", "credit": "24.00"}]})  # unbalanced
    good2 = queue(conn, {**FEE, "memo": "Second fee"})
    done = queue(conn, {**FEE, "memo": "Already rejected"})
    review_queue.reject(conn, done, "RG", "duplicate")

    result = review_queue.approve_batch(conn, [good1, bad, good2, done, good1], "RG", "March close")
    assert [i.proposal_id for i in result.items] == [good1, bad, good2, done]          # de-duplicated, in order
    assert [i.outcome for i in result.items] == ["approved", "blocked", "approved", "skipped"]
    assert result.by_outcome("blocked")[0].errors[0]["code"] == "unbalanced"
    assert result.by_outcome("skipped")[0].detail == "already rejected"
    assert posted(conn) == 2
    assert review_queue.get_proposal(conn, bad)["status"] == "pending"

    # Every approval is recorded individually, with the named reviewer, inside the batch envelope.
    approved = [r for r in conn.execute("SELECT actor, target FROM audit_log WHERE action = 'proposal.approved'")]
    assert {(r["actor"], r["target"]) for r in approved} == {("RG", f"proposal:{good1}"), ("RG", f"proposal:{good2}")}
    started, completed = events(conn, "proposal.batch_started"), events(conn, "proposal.batch_completed")
    assert started[0]["proposal_ids"] == [good1, bad, good2, done] and started[0]["_actor"] == "RG"
    assert completed[0]["approved"] == [good1, good2]
    assert completed[0]["blocked"] == {str(bad): ["unbalanced"]}
    assert completed[0]["skipped"] == {str(done): "already rejected"}
    assert audit.verify_chain(conn).ok


@pytest.mark.parametrize("reviewer", ["", "  ", "x"])
def test_named_reviewer_required_before_anything_happens(ws, reviewer):
    conn = ws.connect()
    pid = queue(conn, FEE)
    before = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    with pytest.raises(review_queue.ReviewError, match="name or initials"):
        review_queue.approve_batch(conn, [pid], reviewer)
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == before
    assert posted(conn) == 0 and review_queue.get_proposal(conn, pid)["status"] == "pending"


def test_period_lock_is_enforced_per_item(ws):
    conn = ws.connect()
    early = queue(conn, {**FEE, "date": "2026-03-15"})
    late = queue(conn, {**FEE, "date": "2026-04-15"})
    period.set_period_lock(conn, "2026-03-31", "RG")          # set after queuing
    result = review_queue.approve_batch(conn, [early, late], "RG")
    assert {i.proposal_id: i.outcome for i in result.items} == {early: "blocked", late: "approved"}
    assert result.items[0].errors[0]["code"] == "period_locked"
    assert posted(conn) == 1


def test_stored_validation_is_never_trusted(ws):
    conn = ws.connect()
    pid = queue(conn, FEE)
    assert json.loads(review_queue.get_proposal(conn, pid)["validation"])["ok"]
    conn.execute("UPDATE accounts SET active = 0 WHERE code = '6100'")   # chart changes after queuing
    result = review_queue.approve_batch(conn, [pid], "RG")
    assert result.items[0].outcome == "blocked" and result.items[0].errors[0]["code"] == "account_inactive"
    assert posted(conn) == 0


def test_every_item_goes_through_the_single_approval_path(ws, monkeypatch):
    conn = ws.connect()
    ids = [queue(conn, {**FEE, "memo": f"fee {i}"}) for i in range(3)]
    calls = []
    real_validate = review_queue.validate_journal_entry

    def counting_validate(*args, **kwargs):
        calls.append(1)
        return real_validate(*args, **kwargs)

    monkeypatch.setattr(review_queue, "validate_journal_entry", counting_validate)
    review_queue.approve_batch(conn, ids, "RG")
    assert len(calls) == 3                                   # one fresh validation per proposal


def test_database_refusal_is_recorded_and_the_batch_continues(ws, monkeypatch):
    conn = ws.connect()
    a, b = queue(conn, FEE), queue(conn, {**FEE, "memo": "b"})
    real_approve = review_queue.approve

    def refusing(conn_, pid, reviewer, note=""):
        if pid == a:
            raise sqlite3.IntegrityError("entry is unbalanced, has < 2 lines, or lacks human approval")
        return real_approve(conn_, pid, reviewer, note)

    monkeypatch.setattr(review_queue, "approve", refusing)
    result = review_queue.approve_batch(conn, [a, b], "RG")
    assert [i.outcome for i in result.items] == ["blocked", "approved"]
    assert "database refused" in result.items[0].detail
    assert review_queue.get_proposal(conn, a)["status"] == "pending" and posted(conn) == 1
    assert str(a) in events(conn, "proposal.batch_completed")[0]["blocked"]


def test_bank_matches_in_a_batch_record_matches_not_entries(settings, tmp_path):
    from conftest import FakeChat, FakeEmbedder
    from private_ledger.services import Services
    from test_reconciliation import BOOKED, STATEMENT_CSV, post

    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: "{}")
    w = svc.workspaces.create("Recon Co")
    conn = w.connect()
    for b in BOOKED:
        post(conn, *b)
    doc = tmp_path / "bank.csv"
    doc.write_text(STATEMENT_CSV)
    doc_id = svc.ingest(w.id, [(doc, doc.name)])[0].document_id
    ids = [p["proposal_id"] for p in svc.reconcile(w.id, doc_id, "1000").proposals]
    entries_before = posted(conn)
    result = review_queue.approve_batch(conn, ids, "RG")
    assert all(i.outcome == "approved" and i.bank_match_id and i.journal_entry_id is None for i in result.items)
    assert posted(conn) == entries_before
    assert conn.execute("SELECT COUNT(*) FROM bank_matches").fetchone()[0] == len(ids)


def test_input_guards(ws):
    conn = ws.connect()
    with pytest.raises(review_queue.ReviewError, match="Select at least one"):
        review_queue.approve_batch(conn, [], "RG")
    with pytest.raises(review_queue.ReviewError, match="at most"):
        review_queue.approve_batch(conn, range(1, review_queue.MAX_BATCH + 2), "RG")
    result = review_queue.approve_batch(conn, [9999], "RG")
    assert result.items[0].outcome == "skipped" and "not found" in result.items[0].detail


def test_queue_list_shows_validation_as_of_now(ws):
    """A lock set after queuing must turn the list's 'Passes' into 'Fails' before anyone approves."""
    from private_ledger.ui import queries as q

    conn = ws.connect()
    pid = queue(conn, {**FEE, "date": "2026-03-15"})
    assert q.queue_rows(ws, "Pending")[0][4] == "Passes"
    period.set_period_lock(conn, "2026-03-31", "RG")
    assert q.queue_rows(ws, "Pending")[0][4] == "Fails"
    assert json.loads(review_queue.get_proposal(conn, pid)["validation"])["ok"]  # stored record untouched

"""Reversing entries: ordinary proposals, linked to the original, approved by a named human,
re-validated, at most one per entry; the original never changes."""

import json
import sqlite3

import pytest

from private_ledger.controls import audit, corrections, ledger, period, review_queue

RENT = {"date": "2026-04-30", "memo": "April rent", "lines": [
    {"account": "6200", "debit": "2000.00", "memo": "Office lease"}, {"account": "1000", "credit": "2000.00"}]}


@pytest.fixture
def ws(services):
    return services.workspaces.create("Acme Plumbing")


@pytest.fixture
def posted_rent(ws):
    conn = ws.connect()
    pid = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=RENT)
    entry_id = review_queue.approve(conn, pid, "RG").journal_entry_id
    return conn, entry_id


def snapshot(conn, entry_id):
    return (dict(conn.execute("SELECT * FROM journal_entries WHERE id = ?", (entry_id,)).fetchone()),
            [dict(r) for r in conn.execute("SELECT * FROM journal_lines WHERE entry_id = ? ORDER BY line_no",
                                           (entry_id,))])


def test_reversal_is_a_pending_proposal_linked_to_the_original(posted_rent):
    conn, entry_id = posted_rent
    before = snapshot(conn, entry_id)
    pid = corrections.propose_reversal(conn, entry_id, "2026-05-01", "JD", "Lease was cancelled")
    row = review_queue.get_proposal(conn, pid)
    assert row["status"] == "pending" and row["source"] == "user:JD" and row["kind"] == "journal_entry"
    payload = json.loads(row["payload"])
    assert payload == {"date": "2026-05-01", "memo": "Reversal of journal entry #1: April rent", "lines": [
        {"account": "6200", "credit": "2000.00", "memo": "Office lease"}, {"account": "1000", "debit": "2000.00"}]}
    assert corrections.reversal_target(row) == entry_id
    assert "Lease was cancelled" in row["rationale"]
    assert conn.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0] == 1   # nothing posted
    assert snapshot(conn, entry_id) == before


def test_approval_needs_a_named_reviewer_and_nets_to_zero(posted_rent):
    conn, entry_id = posted_rent
    before = snapshot(conn, entry_id)
    pid = corrections.propose_reversal(conn, entry_id, "2026-05-01", "JD", "Lease was cancelled")
    with pytest.raises(review_queue.ReviewError):
        review_queue.approve(conn, pid, "")
    d = review_queue.approve(conn, pid, "RG")
    assert d.status == "approved" and d.journal_entry_id == 2
    tb = {r["code"]: r["debit_cents"] - r["credit_cents"] for r in ledger.trial_balance(conn)}
    assert tb["6200"] == 0 and tb["1000"] == 0
    assert snapshot(conn, entry_id) == before                                       # original unchanged
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE journal_entries SET memo = 'edited' WHERE id = ?", (entry_id,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE journal_lines SET debit_cents = 1 WHERE entry_id = ?", (entry_id,))
    assert audit.verify_chain(conn).ok


def test_one_reversal_per_entry_even_if_a_second_is_queued_another_way(posted_rent):
    conn, entry_id = posted_rent
    first = corrections.propose_reversal(conn, entry_id, "2026-05-01", "JD", "Lease was cancelled")
    with pytest.raises(corrections.CorrectionError, match="already waiting for review"):
        corrections.propose_reversal(conn, entry_id, "2026-05-02", "JD", "Second attempt")
    # Someone queues a duplicate reversal directly (bypassing propose_reversal).
    row = review_queue.get_proposal(conn, first)
    dup = review_queue.enqueue(conn, source="user:XX", kind="journal_entry", payload=json.loads(row["payload"]),
                               citations=json.loads(row["citations"]))
    assert review_queue.approve(conn, first, "RG").status == "approved"
    d = review_queue.approve(conn, dup, "RG")
    assert d.status == "pending" and d.validation.errors[0]["code"] == "already_reversed"
    with pytest.raises(corrections.CorrectionError, match="already reversed"):
        corrections.propose_reversal(conn, entry_id, "2026-05-03", "JD", "Third attempt")
    assert conn.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0] == 2


def test_period_lock_applies_to_reversals(posted_rent):
    conn, entry_id = posted_rent
    period.set_period_lock(conn, "2026-04-30", "RG")
    with pytest.raises(corrections.CorrectionError, match="locked through 2026-04-30"):
        corrections.propose_reversal(conn, entry_id, "2026-04-15", "JD", "Back-dated attempt")
    pid = corrections.propose_reversal(conn, entry_id, "2026-05-10", "JD", "Lease was cancelled")
    period.set_period_lock(conn, "2026-05-31", "RG")                                  # lock moves past it
    d = review_queue.approve(conn, pid, "RG")
    assert d.status == "pending" and d.validation.errors[0]["code"] == "period_locked"


@pytest.mark.parametrize("entry, proposer, reason, message", [
    (99, "JD", "Lease cancelled", "not a posted entry"),
    (1, "", "Lease cancelled", "proposer"),
    (1, "JD", "x", "reason"),
])
def test_input_guards(posted_rent, entry, proposer, reason, message):
    conn, _ = posted_rent
    with pytest.raises(corrections.CorrectionError, match=message):
        corrections.propose_reversal(conn, entry, "2026-05-01", proposer, reason)


def test_pending_proposals_cannot_be_reversed_and_clients_are_isolated(services, posted_rent):
    conn, entry_id = posted_rent
    review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload={**RENT, "memo": "pending one"})
    with pytest.raises(corrections.CorrectionError, match="not a posted entry"):
        corrections.propose_reversal(conn, 2, "2026-05-01", "JD", "Not posted yet")
    other = services.workspaces.create("Other Co").connect()
    with pytest.raises(corrections.CorrectionError, match="not a posted entry"):
        corrections.propose_reversal(other, entry_id, "2026-05-01", "JD", "Wrong client")

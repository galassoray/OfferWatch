"""The control layer holds even when someone writes to the database directly."""

import sqlite3

import pytest

from private_ledger.agents.proposals import submit_journal_entry_proposal
from private_ledger.controls import audit, ledger, review_queue
from private_ledger.db import transaction

GOOD = {"date": "2026-03-31", "memo": "Bank fees", "lines": [
    {"account": "6100", "debit": "25.00"}, {"account": "1000", "credit": "25.00"}]}
BAD = {"date": "2026-03-31", "memo": "Off by a cent", "lines": [
    {"account": "6100", "debit": "25.00"}, {"account": "1000", "credit": "24.99"}]}


@pytest.fixture
def ws(services):
    return services.workspaces.create("Acme Plumbing LLC")


def posted_count(conn):
    return conn.execute("SELECT COUNT(*) FROM journal_entries WHERE status='posted'").fetchone()[0]


def test_agent_proposal_waits_for_human_then_posts(ws):
    pid = submit_journal_entry_proposal(ws, "categorizer", GOOD, "Monthly fee on statement", [{"chunk": "x"}])
    conn = ws.connect()
    assert posted_count(conn) == 0
    assert review_queue.get_proposal(conn, pid)["status"] == "pending"

    d = review_queue.approve(conn, pid, "RG", "matches statement")
    assert d.status == "approved" and d.journal_entry_id
    assert posted_count(conn) == 1
    tb = {r["code"]: r for r in ledger.trial_balance(conn)}
    assert tb["6100"]["debit_cents"] == 2500 and tb["1000"]["credit_cents"] == 2500
    actions = [r["action"] for r in audit.recent(conn)]
    assert {"proposal.queued", "proposal.approved", "ledger.posted"} <= set(actions)
    assert audit.verify_chain(conn).ok


def test_invalid_proposal_cannot_be_approved(ws):
    pid = submit_journal_entry_proposal(ws, "categorizer", BAD, "")
    conn = ws.connect()
    d = review_queue.approve(conn, pid, "RG")
    assert d.status == "pending" and not d.validation.ok
    assert posted_count(conn) == 0
    assert review_queue.get_proposal(conn, pid)["status"] == "pending"
    assert audit.recent(conn, 1)[0]["action"] == "proposal.approval_blocked"


def test_reviewer_required_and_decided_once(ws):
    pid = submit_journal_entry_proposal(ws, "categorizer", GOOD, "")
    conn = ws.connect()
    with pytest.raises(review_queue.ReviewError):
        review_queue.approve(conn, pid, "  ")
    review_queue.reject(conn, pid, "RG", "duplicate")
    with pytest.raises(review_queue.ReviewError):
        review_queue.approve(conn, pid, "RG")


def test_database_refuses_direct_posting_without_approval(ws):
    pid = submit_journal_entry_proposal(ws, "rogue", GOOD, "")
    conn = ws.connect()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO journal_entries (proposal_id, entry_date, status) VALUES (?, '2026-03-31', 'posted')", (pid,))
    conn.execute("INSERT INTO journal_entries (proposal_id, entry_date, status) VALUES (?, '2026-03-31', 'staging')", (pid,))
    eid = conn.execute("SELECT id FROM journal_entries").fetchone()[0]
    conn.execute("INSERT INTO journal_lines (entry_id, line_no, account_code, debit_cents) VALUES (?, 1, '6100', 2500)", (eid,))
    conn.execute("INSERT INTO journal_lines (entry_id, line_no, account_code, credit_cents) VALUES (?, 2, '1000', 2500)", (eid,))
    with pytest.raises(sqlite3.IntegrityError, match="lacks human approval"):
        conn.execute("UPDATE journal_entries SET status='posted', posted_by='agent', posted_at='x' WHERE id=?", (eid,))


def test_database_refuses_unbalanced_posting_even_if_approved(ws):
    pid = submit_journal_entry_proposal(ws, "rogue", GOOD, "")
    conn = ws.connect()
    conn.execute("UPDATE proposals SET status='approved', decided_by='RG', decided_at='now' WHERE id=?", (pid,))
    conn.execute("INSERT INTO journal_entries (proposal_id, entry_date, status) VALUES (?, '2026-03-31', 'staging')", (pid,))
    eid = conn.execute("SELECT id FROM journal_entries").fetchone()[0]
    conn.execute("INSERT INTO journal_lines (entry_id, line_no, account_code, debit_cents) VALUES (?, 1, '6100', 2500)", (eid,))
    conn.execute("INSERT INTO journal_lines (entry_id, line_no, account_code, credit_cents) VALUES (?, 2, '1000', 2499)", (eid,))
    with pytest.raises(sqlite3.IntegrityError, match="unbalanced"):
        conn.execute("UPDATE journal_entries SET status='posted', posted_by='RG', posted_at='x' WHERE id=?", (eid,))
    with pytest.raises(sqlite3.IntegrityError):  # one-sided CHECK
        conn.execute("INSERT INTO journal_lines (entry_id, line_no, account_code, debit_cents, credit_cents) "
                     "VALUES (?, 3, '1000', 1, 1)", (eid,))


def test_posted_entries_and_proposals_are_immutable(ws):
    pid = submit_journal_entry_proposal(ws, "categorizer", GOOD, "")
    conn = ws.connect()
    eid = review_queue.approve(conn, pid, "RG").journal_entry_id
    for sql in (
        "UPDATE journal_entries SET memo='x' WHERE id=?",
        "DELETE FROM journal_entries WHERE id=?",
        "UPDATE journal_lines SET debit_cents=1 WHERE entry_id=?",
        "DELETE FROM journal_lines WHERE entry_id=?",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql, (eid,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE proposals SET payload='{}' WHERE id=?", (pid,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM proposals WHERE id=?", (pid,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO proposals (created_at, source, kind, payload, status) "
                     "VALUES ('x','agent:a','journal_entry','{}','approved')")


def test_audit_log_is_append_only_and_tamper_evident(ws):
    conn = ws.connect()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE audit_log SET actor='someone-else'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM audit_log")
    assert audit.verify_chain(conn).ok
    # Simulate an out-of-band edit with a SQLite tool that drops the trigger first.
    conn.execute("DROP TRIGGER audit_no_update")
    conn.execute("UPDATE audit_log SET details='{\"name\":\"Other\"}' WHERE seq=1")
    check = audit.verify_chain(conn)
    assert not check.ok and check.first_bad_seq == 1


def test_audit_record_requires_transaction(ws):
    conn = ws.connect()
    with pytest.raises(RuntimeError):
        audit.record(conn, "x", "y")
    with transaction(conn):
        audit.record(conn, "RG", "test.event", "t", {"a": 1})
    assert audit.verify_chain(conn).ok


def test_enqueue_rejects_bad_source_and_kind(ws):
    conn = ws.connect()
    with pytest.raises(review_queue.ReviewError):
        review_queue.enqueue(conn, source="llm", kind="journal_entry", payload=GOOD)
    with pytest.raises(review_queue.ReviewError):
        review_queue.enqueue(conn, source="agent:x", kind="wire_transfer", payload=GOOD)

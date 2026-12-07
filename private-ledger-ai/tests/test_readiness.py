"""Close readiness, Home in sync with the latest run, and one-click period preparation run twice:
never posts, and the second click proposes the matches for entries approved after the first."""

import json

import pytest

from conftest import FakeChat, FakeEmbedder
from test_automation import RouterLLM, counts, forbid_writers, snapshot
from private_ledger import practice
from private_ledger.controls import review_queue
from private_ledger.reports import close_package
from private_ledger.services import Services
from private_ledger.ui import queries as q

NO_ENTRY = '{"decision": "no_entry", "reason": "unclear"}'


@pytest.fixture
def practice_books(settings):
    def make(complete=None):
        svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=complete or RouterLLM())
        ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
        conn = ws.connect()
        review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
        return svc, ws, conn
    return make


def level(ws, start="2026-03-01", end="2026-03-31"):
    return close_package.build_package(ws, start, end, q.priority_items(ws)).readiness


def test_readiness_levels(practice_books, services):
    # Postings but no statement: needs documents.
    ws = services.workspaces.create("Paper Co")
    conn = ws.connect()
    review_queue.approve(conn, review_queue.enqueue(conn, source="user:RG", kind="journal_entry", payload={
        "date": "2026-03-05", "memo": "Sale", "lines": [{"account": "1000", "debit": "50.00"},
                                                         {"account": "4000", "credit": "50.00"}]}), "RG")
    r = level(ws)
    assert r.level == "needs_documents" and r.label == "Needs documents" and "account 1000" in r.summary
    # A judgment note blocks; a statement that stops before the period end needs documents.
    svc, ws, conn = practice_books(lambda m, s: NO_ENTRY)
    svc.process_statement(ws.id, conn.execute("SELECT id FROM documents").fetchone()["id"], "1000")
    r = level(ws)
    assert r.level == "blocked" and r.label.startswith("Blocked by ") and r.blocking >= 1
    assert level(ws, end="2026-04-30").level == "needs_documents"
    # Everything drafted with confidence: ready for review.
    svc, ws, conn = practice_books()
    first = svc.process_statement(ws.id, conn.execute("SELECT id FROM documents").fetchone()["id"], "1000")
    r = level(ws)
    assert r.level == "review" and r.label == f"Ready for review ({len(first.proposal_ids)} items)"
    assert r.summary.startswith("Nothing needs research")


def test_one_click_twice_matches_what_was_approved_and_reaches_ready(practice_books, monkeypatch):
    svc, ws, conn = practice_books()
    first = svc.prepare_period_close(ws.id, "2026-03-01", "2026-03-31")
    assert first.status == "completed" and first.package.readiness.level == "review"
    assert "Close readiness: Ready for review" in first.message
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    forbid_writers(monkeypatch)
    before = snapshot(conn)
    second = svc.prepare_period_close(ws.id, "2026-03-01", "2026-03-31")
    after = snapshot(conn)
    assert {k: v for k, v in after.items() if k not in ("proposals", "seq")} == \
        {k: v for k, v in before.items() if k not in ("proposals", "seq")}
    (doc, name, again), = second.refreshed
    assert name == "practice_bank_statement.csv" and len(again.match_proposal_ids) == 1
    assert set(again.proposal_ids) <= set(second.proposal_ids)
    new = set(after["proposals"]) - set(before["proposals"])
    assert new == set(second.proposal_ids)
    assert all(review_queue.get_proposal(conn, p)["status"] == "pending" for p in new)
    text = second.export.saved.read_text(encoding="utf-8-sig")
    assert "processed again (entries approved since)" in text and "Close readiness," in text
    monkeypatch.undo()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    r = level(ws)
    assert r.level == "ready" and r.label == "Ready to close" and "Lock the period yourself" in r.summary
    a = q.attention(ws)
    assert a.readiness.level == "ready" and a.period == ("2026-03-01", "2026-03-31")


def test_home_describes_the_period_of_the_latest_run(practice_books):
    svc, ws, conn = practice_books()
    svc.prepare_period_close(ws.id, "2026-03-15", "2026-04-30")
    a = q.attention(ws)
    assert a.period == ("2026-03-15", "2026-04-30") and a.readiness.level == "needs_documents"
    assert any("before the period end 2026-04-30" in line for line in a.lines)
    run = json.loads(conn.execute("SELECT details FROM audit_log WHERE action = 'agent.run' AND "
                                  "target = 'agent:period-close' ORDER BY seq DESC LIMIT 1").fetchone()["details"])
    assert run["readiness"] == "Needs documents"

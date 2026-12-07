"""Smarter review order and the Home daily driver: signals, high priority, read-only."""

import json

from conftest import FakeChat, FakeEmbedder
from test_automation import RouterLLM, counts
from private_ledger import practice
from private_ledger.controls import review_queue
from private_ledger.controls.priority import LARGE_AMOUNT_CENTS, review_priority
from private_ledger.entries.common import read_chart
from private_ledger.services import Services
from private_ledger.ui import queries as q


def entry(day, amount, debit="6100", credit="1000", memo="Fee"):
    return {"date": day, "memo": memo, "lines": [{"account": debit, "debit": amount},
                                                 {"account": credit, "credit": amount}]}


def strong(*notes):
    return [{"type": "evidence", "strength": "strong", "label": "Strong citations",
             "notes": ["every amount appears in the cited text", *notes]}]


def test_signals_order_items_within_their_group(services):
    ws = services.workspaces.create("Signals Co")
    conn = ws.connect()
    add = lambda payload, cites=None, kind="journal_entry": review_queue.enqueue(  # noqa: E731
        conn, source="agent:journal-drafter", kind=kind, payload=payload, citations=cites or [])
    small = add(entry("2026-03-03", "40.00"), strong())
    big = add(entry("2026-03-04", "6200.00", "1500", memo="Truck"), strong())
    blocking = add(entry("2026-03-31", "1.25", "1000", "4000", "Interest"),
                   strong("records statement line 2026-03-31 'Interest earned' 1.25 on account 1000"))
    medium = add({"title": "Round amount", "severity": "medium", "finding": "Entry is a round 2,000.00 amount"},
                 kind="review_note")
    created = review_queue.get_proposal(conn, medium)["created_at"][:10]
    items = review_priority(conn, read_chart(ws), None, today=created)
    by_id = {p.proposal_id: p for p in items}
    # Same group (quick approval): the one holding up the reconciliation first, then the larger amount.
    assert [p.proposal_id for p in items if p.group == 5] == [blocking, big, small]
    assert by_id[blocking].blocks_reconciliation and by_id[blocking].high
    assert "approving it lets the reconciliation complete" in by_id[blocking].reason
    assert by_id[big].high and by_id[big].amount_cents >= LARGE_AMOUNT_CENTS and "a large amount (6,200.00)" in \
        by_id[big].reason
    assert not by_id[small].high
    # Age: computed against "today"; a medium finding left waiting becomes high priority.
    assert by_id[medium].age_days == 0 and not by_id[medium].high
    later = {p.proposal_id: p for p in review_priority(conn, read_chart(ws), None, today="2099-01-01")}
    assert later[medium].high and later[medium].age_days > 14 and "waiting" in later[medium].reason


def test_high_priority_view_and_home_attention_follow_the_suggested_order(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    r = svc.prepare_everything(ws.id)
    before = counts(conn), [tuple(p) for p in review_queue.list_proposals(conn)]
    rows = q.queue_rows(ws, "High priority")
    high = [p for p in q.priority_items(ws) if p.high]
    assert [row[0] for row in rows] == [p.proposal_id for p in high]
    interest = next(p for p in high if p.blocks_reconciliation)
    assert interest.kind == "journal_entry" and "Interest earned" in interest.what
    a = q.attention(ws)
    assert a.high == len(high) and a.first_high == high[0].proposal_id
    assert any("holding up a bank reconciliation" in line for line in a.lines)
    assert any("statement line(s) not in the books (2026-03-01 to 2026-03-31)" in line for line in a.lines)
    assert a.last_run.split(" · ", 1)[1].startswith(f"Hands-off preparation {r.batch_id}")
    # Reading priorities and attention changes nothing.
    assert (counts(conn), [tuple(p) for p in review_queue.list_proposals(conn)]) == before


def test_empty_queue_has_nothing_urgent(services):
    ws = services.workspaces.create("Calm Co")
    a = q.attention(ws)
    assert a.high == 0 and a.lines == [] and a.last_run == "" and q.queue_rows(ws, "High priority") == []

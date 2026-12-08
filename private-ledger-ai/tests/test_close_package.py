"""Close package: open items, cash position from posted entries only, next actions; audited CSV and PDF;
building it never changes the books."""

import json

import pytest

from conftest import FakeChat, FakeEmbedder
from test_automation import RouterLLM, counts, forbid_writers
from private_ledger import practice
from private_ledger.controls import audit, chart, review_queue
from private_ledger.controls.period import get_period_lock
from private_ledger.reports import close_package
from private_ledger.services import Services


@pytest.fixture
def processed(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    first = svc.process_statement(ws.id, doc, "1000")
    return svc, ws, conn, doc, first


def posted_cash(conn, code="1000", end="2026-03-31"):
    return conn.execute("SELECT COALESCE(SUM(l.debit_cents - l.credit_cents), 0) FROM journal_lines l JOIN "
                        "journal_entries e ON e.id = l.entry_id WHERE e.status = 'posted' AND l.account_code = ? "
                        "AND e.entry_date <= ?", (code, end)).fetchone()[0]


def test_month_end_pack_carries_the_close_package_and_changes_nothing(processed, monkeypatch):
    svc, ws, conn, doc, first = processed
    forbid_writers(monkeypatch)
    lock = get_period_lock(conn)
    before = counts(conn)
    pack = svc.prepare_month_end_pack(ws.id, "2026-03")
    assert counts(conn) == before and get_period_lock(conn) == lock
    pkg = pack.package
    (cash,) = pkg.cash
    # Posted entries only: the drafted interest entry (1.25) is waiting and not in the balance.
    assert cash.closing_cents == posted_cash(conn) == 922500
    assert cash.statement_closing_cents == 967625 and cash.outstanding_cents == -45000
    assert cash.unrecorded_cents == 125 and cash.unexplained_cents == 0
    assert cash.pending_count == 1 and cash.pending_net_cents == 125
    (line,) = pkg.open_items.unmatched
    assert line["description"] == "Interest earned" and line["drafted"] == first.entry_proposal_ids[0]
    assert pkg.open_items.waiting["journal_entry"] == 1
    assert any("1 already have a drafted entry waiting" in a for a in pkg.next_actions)
    assert not any("unexplained difference" in a for a in pkg.next_actions)
    assert pkg.next_actions[0].startswith("Step 1. Review Queue: approve or reject the 1 entry with strong "
                                          f"citations (proposal #{first.entry_proposal_ids[0]})")
    assert pkg.next_actions[-1].startswith(f"Step {len(pkg.next_actions)}. Then download this package again")
    text = pack.export.saved.read_text(encoding="utf-8-sig")
    for section in ("5. Open items", "6. Cash position (2026-03-01 to 2026-03-31, posted entries only)",
                    "7. Suggested next actions"):
        assert section in text
    assert "Interest earned 1.25 (entry drafted: #" in text
    pdf = pack.export_pdf.saved.read_bytes()
    assert pdf.startswith(b"%PDF") and pack.export_pdf.saved.suffix == ".pdf"
    events = [json.loads(r["details"]) for r in conn.execute(
        "SELECT details FROM audit_log WHERE action = 'month_end.pack_exported' ORDER BY seq")]
    assert [e.get("format", "csv") for e in events] == ["csv", "pdf"]
    assert events[1]["sha256"] and audit.verify_chain(conn).ok


def test_a_reconciliation_older_than_the_books_asks_for_a_rerun(processed):
    svc, ws, conn, doc, first = processed
    review_queue.approve_batch(conn, first.proposal_ids, "RG")
    # A person books a fee that is not on the statement.
    pid = review_queue.enqueue(conn, source="user:RG", kind="journal_entry", payload={
        "date": "2026-03-20", "memo": "Fee booked twice", "lines": [{"account": "6100", "debit": "10.00"},
                                                                    {"account": "1000", "credit": "10.00"}]})
    review_queue.approve(conn, pid, "RG")
    pkg = close_package.build_package(ws, "2026-03-01", "2026-03-31", [])
    assert pkg.cash[0].stale and pkg.cash[0].unexplained_cents is None
    assert any("run Process end to end again to refresh" in a for a in pkg.next_actions)
    svc.process_statement(ws.id, doc, "1000")          # the fee is now an outstanding ledger item
    pkg = close_package.build_package(ws, "2026-03-01", "2026-03-31", [])
    c = pkg.cash[0]
    assert not c.stale and c.unexplained_cents == 0 and c.outstanding_cents == -46000 and c.unrecorded_cents == 0
    assert pkg.open_items.unmatched == []


def test_an_unexplained_difference_is_a_next_action():
    pkg = close_package.ClosePackage("2026-03-01", "2026-03-31")
    pkg.cash = [close_package.CashPosition("1000", "Operating cash", 0, 10000, 0, 10000, 9000)]
    assert pkg.cash[0].unexplained_cents == -1000
    assert close_package.next_actions(pkg)[0] == (
        "Step 1. Bank Reconciliation: account 1000 has an unexplained difference of -10.00 after outstanding items and "
        "statement lines not yet in the books; find it before closing.")


def test_unreconciled_cash_accounts_and_an_empty_queue(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspaces.create("Quiet Co")
    conn = ws.connect()
    pkg = close_package.build_package(ws, "2026-03-01", "2026-03-31", [])
    assert pkg.next_actions == [pkg.next_actions[0]] and "lock the period yourself" in pkg.next_actions[0]
    chart.import_chart(conn, [chart.ChartRow("row 2", "1010", "Savings bank account", "asset", "")], "RG", "f", "s")
    pid = review_queue.enqueue(conn, source="user:RG", kind="journal_entry", payload={
        "date": "2026-03-05", "memo": "Transfer to savings", "lines": [{"account": "1010", "debit": "500.00"},
                                                                       {"account": "1000", "credit": "500.00"}]})
    review_queue.approve(conn, pid, "RG")
    pkg = close_package.build_package(ws, "2026-03-01", "2026-03-31", [])
    assert {c.account: c.closing_cents for c in pkg.cash} == {"1000": -50000, "1010": 50000}
    assert sorted(pkg.open_items.unreconciled) == ["1000", "1010"]
    assert any("account 1010 has postings in the period but no statement was reconciled" in a
               for a in pkg.next_actions)
    assert all(c.unexplained_cents is None for c in pkg.cash)

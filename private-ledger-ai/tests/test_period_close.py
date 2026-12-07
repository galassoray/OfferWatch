"""Prepare period close: the fullest safe package for a date range; it never posts, matches or locks."""

import json

import pytest

from conftest import FakeChat, FakeEmbedder
from test_automation import INVOICE, PAID, RECEIPT, RouterLLM, forbid_writers, snapshot
from private_ledger import practice
from private_ledger.agents import period_close
from private_ledger.controls import audit, period, review_queue
from private_ledger.controls.priority import proposal_origins
from private_ledger.services import Services
from private_ledger.ui import queries as q


@pytest.fixture
def books(settings, tmp_path):
    llm = RouterLLM()
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    files = []
    for name, text in (("inv_2041.txt", INVOICE), ("paid_2041.txt", PAID), ("depot.txt", RECEIPT)):
        (tmp_path / name).write_text(text, encoding="utf-8")
        files.append((tmp_path / name, name))
    return svc, ws, conn, llm, files


def test_period_close_prepares_the_fullest_package_and_never_posts(books, monkeypatch):
    svc, ws, conn, llm, files = books
    forbid_writers(monkeypatch)
    before = snapshot(conn)
    r = svc.prepare_period_close(ws.id, "2026-03-01", "2026-03-31", files)
    after = snapshot(conn)
    assert {k: v for k, v in after.items() if k not in ("proposals", "seq")} == \
        {k: v for k, v in before.items() if k not in ("proposals", "seq")}
    assert all(after["proposals"][p] == row for p, row in before["proposals"].items())
    assert r.status == "completed", r.message
    prep = r.preparation
    (a,) = prep.assemblies
    assert a.status == "proposed" and a.names == ["inv_2041.txt", "paid_2041.txt"]
    assert [s.status for s in prep.statements] == ["processed"]
    assert [cl.month for cl in r.checklists] == ["2026-03"]
    (wp,) = r.workpapers
    assert wp.saved.suffix == ".pdf" and wp.saved.read_bytes().startswith(b"%PDF")
    # The documents are dated in April: the package says so instead of silently filing them in March.
    assert {o["date"] for o in r.outside_period} == {"2026-04-20", "2026-04-09"}
    assert r.package.cash[0].unexplained_cents == 0 and r.package.next_actions
    new = set(after["proposals"]) - set(before["proposals"])
    assert new == set(r.proposal_ids) and new
    assert all(review_queue.get_proposal(conn, p)["status"] == "pending" for p in new)
    origins = proposal_origins(conn)
    assert {origins[p]["batch_id"] for p in new} == {r.batch_id}
    assert {origins[p]["label"] for p in new} == {f"Period close {r.batch_id}"}
    text = r.export.saved.read_text(encoding="utf-8-sig")
    for section in ("1. Documents", "2. Bank statements", "3. Month-end checklists", "4. Suggested review order",
                    "5. Prepared entries dated outside the period", "6. Open items", "7. Cash position",
                    "8. Suggested next actions", "Workpaper saved"):
        assert section in text, section
    assert r.export_pdf.saved.read_bytes().startswith(b"%PDF")
    actions = [row["action"] for row in conn.execute("SELECT action FROM audit_log WHERE seq > ?", (before["seq"],))]
    assert actions.count("period_close.exported") == 2 and actions.count("reconciliation.report_saved") == 1
    assert not {"ledger.posted", "proposal.approved", "proposal.rejected", "period_lock.changed",
                "reconciliation.matched", "reconciliation.group_matched"} & set(actions)
    names = [row[1] for row in q.agent_activity_rows(ws) if r.batch_id in row[1]]
    assert names[0] == f"▶ Period close (run {r.batch_id})" and all(n.startswith("↳") for n in names[1:])
    assert "↳ Hands-off preparation (part of run " + r.batch_id + ")" in names
    assert audit.verify_chain(conn).ok


def test_period_close_refuses_locked_or_invalid_ranges_before_doing_anything(books):
    svc, ws, conn, llm, files = books
    period.set_period_lock(conn, "2026-03-31", "RG", "March closed")
    before = len(review_queue.list_proposals(conn))
    r = svc.prepare_period_close(ws.id, "2026-03-01", "2026-03-31", files)
    assert r.status == "refused" and "locked through 2026-03-31" in r.message and r.export is None
    assert llm.calls == [] and len(review_queue.list_proposals(conn)) == before
    assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1      # nothing uploaded
    run = json.loads(audit.recent(conn, 1)[0]["details"])
    assert run["outcome"] == "refused" and run["period"] == ["2026-03-01", "2026-03-31"]
    for start, end, why in (("2026-04-31", "2026-05-01", "two dates"), ("2026-05-01", "2026-04-01", "ends before"),
                            ("2026-01-01", "2027-06-30", "at most 366 days")):
        assert why in svc.prepare_period_close(ws.id, start, end).message
    # A range that starts inside the lock is prepared, with a warning.
    r = svc.prepare_period_close(ws.id, "2026-03-15", "2026-04-30")
    assert r.status == "completed" and "locked through 2026-03-31" in r.warnings[0]
    assert [cl.month for cl in r.checklists] == ["2026-03", "2026-04"]
    assert period.get_period_lock(conn) == "2026-03-31"


def test_period_close_stops_after_preparation_when_asked(books, monkeypatch):
    svc, ws, conn, llm, files = books
    monkeypatch.setattr(period_close.month_end, "run_month_end",
                        lambda *a, **k: pytest.fail("the checklist must not run after a stop"))
    original = svc._hands_off

    def stop_after(*a, **k):
        res = original(*a, **k)
        svc.stop_automation(ws.id)
        return res

    monkeypatch.setattr(svc, "_hands_off", stop_after)
    r = svc.prepare_period_close(ws.id, "2026-03-01", "2026-03-31", files)
    assert r.status == "stopped" and r.checklists == [] and "Stopped early" in r.message
    assert r.package is not None and r.export is not None


def test_months_in_a_range():
    assert period_close.months_in("2026-11-15", "2027-02-03") == ["2026-11", "2026-12", "2027-01", "2027-02"]

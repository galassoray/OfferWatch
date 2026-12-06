"""Practice client: sample data arrives as pending proposals and teaches the full workflow."""

from conftest import FakeChat, FakeEmbedder
from private_ledger import practice
from private_ledger.controls import audit, review_queue
from private_ledger.reports.reconciliation import reconciliation_summary
from private_ledger.services import Services


def test_practice_client_queues_entries_without_posting_and_reconciles_after_approval(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: "{}")
    real = svc.workspaces.create("Real Client LLC")
    res = practice.create_practice_workspace(svc, "RG")
    assert res.name == practice.PRACTICE_NAME and res.queued == 7 and res.rejected == 0
    assert res.statement_status == "indexed"
    again = practice.create_practice_workspace(svc, "RG")
    assert again.name == practice.PRACTICE_NAME + " 2" and again.client_id != res.client_id

    ws = svc.workspace(res.client_id)
    conn = ws.connect()
    assert conn.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0] == 0     # nothing posted
    pending = review_queue.list_proposals(conn)
    assert len(pending) == 7 and {r["source"] for r in pending} == {"user:bulk-upload"}
    assert "practice.loaded" in {r["action"] for r in audit.recent(conn, 20)}
    assert real.connect().execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0  # isolated

    batch = review_queue.approve_batch(conn, [r["id"] for r in pending], "RG")
    assert len(batch.by_outcome("approved")) == 7
    docs = conn.execute("SELECT id FROM documents").fetchall()
    r = svc.reconcile(ws.id, docs[0]["id"], "1000")
    assert r.status == "completed", r.message
    splits = sorted({p["split"] for p in r.proposals if p.get("split")})
    assert splits == ["1 statement line = 2 ledger lines", "2 statement lines = 1 ledger line"]
    assert [e["description"] for e in r.exceptions] == ["Interest earned"]
    assert [o["memo"] for o in r.outstanding] == ["Check 1043 to Supply Co"]
    sm = reconciliation_summary(r)
    assert sm["status"] == "reconciled" and sm["adjusted_bank"] == sm["adjusted_book"] == 922625
    assert audit.verify_chain(conn).ok
